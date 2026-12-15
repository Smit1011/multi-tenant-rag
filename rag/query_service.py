import time
import sqlite3
import tiktoken
from typing import Dict, Any, AsyncIterator, List, Optional
from dataclasses import dataclass, asdict
from pathlib import Path
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.ingestion.chunk_store import ChunkStore
from rag.retrieval.faiss_retriever import FAISSRetriever
from rag.retrieval.comparison_retriever import ComparisonRetriever
from rag.retrieval.context_builder import ContextBuilder
from rag.retrieval.content_resolver import ChunkContentResolver
from rag.retrieval.prompt_builder import build_prompt, format_history
from rag.retrieval.acl_filter import QueryIdentity
from rag.generation.llm_client import GroqClient
from rag.generation.citation_validator import validate_citations

@dataclass
class QueryResponse:
    answer: str
    citations: list
    blocked_count: int
    
    # Bifurcated results
    semantic_results: Dict[str, Any] = None
    bm25_results: Dict[str, Any] = None
    
    # Enhanced metrics
    query: str = ""
    search_query: str = ""
    identity: Dict[str, Any] = None
    memory_turns: list = None
    total_retrieved: int = 0
    authorized_chunks: int = 0
    raw_candidates: list = None
    filtered_chunks: list = None
    memory_tokens: int = 0
    context_tokens: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 1
    retrieval_latency_ms: float = 0.0
    context_build_latency_ms: float = 0.0
    llm_latency_ms: float = 0.0
    total_latency_ms: float = 0.0

class CLISessionMemory:
    """SQLite-backed sliding-window memory for terminal CLI queries."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cli_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    clearance INTEGER NOT NULL,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    def clear_session(self, tenant_id: str, user_id: str, session_id: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "DELETE FROM cli_turns WHERE tenant_id = ? AND user_id = ? AND session_id = ?",
                (tenant_id, user_id, session_id),
            )
            conn.commit()

    def get_last_k_turns(
        self, tenant_id: str, user_id: str, session_id: str, clearance: int, k: int = 3
    ) -> List[Dict[str, str]]:
        if k <= 0:
            return []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT question, answer
                FROM cli_turns
                WHERE tenant_id = ? AND user_id = ? AND session_id = ? AND clearance <= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (tenant_id, user_id, session_id, clearance, k),
            ).fetchall()
        rows.reverse()
        return [{"question": q, "answer": a} for q, a in rows]

    def append_turn(
        self, tenant_id: str, user_id: str, session_id: str, clearance: int, question: str, answer: str
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO cli_turns (tenant_id, user_id, session_id, clearance, question, answer)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (tenant_id, user_id, session_id, clearance, question, answer),
            )
            conn.commit()


class QueryService:
    def __init__(self, index_dir: Path, chunks_db: Path):
        self.embedder = Embedder()
        self.comparison_retriever = ComparisonRetriever(index_dir, self.embedder)
        self.content_resolver = ChunkContentResolver(chunks_db)
        self.context_builder = ContextBuilder(content_resolver=self.content_resolver)
        self.llm_client = GroqClient()
        self.encoder = tiktoken.get_encoding("cl100k_base")

    async def _condense_followup(
        self, history: Optional[List[Dict[str, str]]], question: str
    ) -> str:
        if not history:
            return question
        turns = "\n".join(
            f"User: {t['question']}\nAssistant: {t['answer'][:300]}" for t in history
        )
        condense_prompt = (
            "Given the recent conversation and the follow-up question, rewrite the follow-up "
            "into a clear, standalone search query. Keep exact document names, IDs, and entities. "
            "Output ONLY the rewritten search query, nothing else.\n\n"
            f"Conversation:\n{turns}\n\n"
            f"Follow-up question: {question}\n\n"
            "Standalone search query:"
        )
        try:
            rewritten = ""
            async for token in self.llm_client.generate(condense_prompt):
                rewritten += token
            cleaned = rewritten.strip().strip('"').strip("'")
            return cleaned if cleaned else question
        except Exception:
            return question

    async def query(
        self,
        question: str,
        identity: QueryIdentity,
        k: int = 5,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> QueryResponse:
        start_total = time.perf_counter()
        history = history or []
        history_block = format_history(history)
        memory_tokens = len(self.encoder.encode(history_block)) if history_block else 0

        llm_calls = 1
        search_query = question
        if history:
            search_query = await self._condense_followup(history, question)
            llm_calls += 1
        
        # 1. RETRIEVAL: Comparison (semantic + BM25)
        retrieval_start = time.perf_counter()
        results = self.comparison_retriever.retrieve(search_query, identity, k=k)
        retrieval_latency = (time.perf_counter() - retrieval_start) * 1000
        
        sem_chunks = results["semantic"]["chunks"]
        bm25_chunks = results["bm25"]["chunks"]
        total_blocked = results["semantic"]["blocked"] + results["bm25"]["blocked"]
        
        # Get raw candidates from FAISS for debugging
        query_vector = self.embedder.embed_single(search_query)
        raw_candidates = self.comparison_retriever.semantic_retriever.indexer.search(query_vector, k=50)
        
        if not sem_chunks and not bm25_chunks:
            total_latency = (time.perf_counter() - start_total) * 1000
            return QueryResponse(
                answer="I couldn't find a supported answer in the documents available to you.",
                citations=[],
                blocked_count=total_blocked,
                query=question,
                search_query=search_query,
                identity={
                    "user_id": identity.user_id,
                    "tenant_id": identity.tenant_id,
                    "role": identity.role,
                    "clearance": identity.clearance,
                    "groups": identity.groups
                },
                memory_turns=history,
                memory_tokens=memory_tokens,
                total_retrieved=len(raw_candidates),
                authorized_chunks=0,
                raw_candidates=[
                    {
                        "doc_id": c.get("doc_id"),
                        "section": c.get("section"),
                        "sensitivity": c.get("sensitivity"),
                        "allowed_roles": c.get("allowed_roles"),
                        "allowed_groups": c.get("allowed_groups"),
                        "similarity_score": c.get("similarity_score", 0)
                    } for c in raw_candidates
                ],
                filtered_chunks=[],
                semantic_results=results["semantic"],
                bm25_results=results["bm25"],
                llm_calls=llm_calls,
                retrieval_latency_ms=retrieval_latency,
                total_latency_ms=total_latency
            )
        
        # 2. CONTEXT BUILD - Separated with method labels
        context_build_start = time.perf_counter()
        context, citation_map = self.context_builder.build_separated(sem_chunks, bm25_chunks)
        context_build_latency = (time.perf_counter() - context_build_start) * 1000
        
        context_tokens = len(self.encoder.encode(context))
        
        # 3. PROMPT BUILD
        prompt = build_prompt(context, question, history=history)
        prompt_tokens = len(self.encoder.encode(prompt))
        
        # 4. LLM GENERATION
        llm_start = time.perf_counter()
        full_answer = ""
        output_tokens = 0
        async for token in self.llm_client.generate(prompt):
            full_answer += token
            output_tokens += len(self.encoder.encode(token))
        llm_latency = (time.perf_counter() - llm_start) * 1000
        
        validated_answer = validate_citations(full_answer, citation_map)
        
        citations = [
            {"id": cid, **meta} for cid, meta in citation_map.items()
        ]
        
        total_latency = (time.perf_counter() - start_total) * 1000
        
        return QueryResponse(
            answer=validated_answer,
            citations=citations,
            blocked_count=total_blocked,
            query=question,
            search_query=search_query,
            identity={
                "user_id": identity.user_id,
                "tenant_id": identity.tenant_id,
                "role": identity.role,
                "clearance": identity.clearance,
                "groups": identity.groups
            },
            memory_turns=history,
            total_retrieved=len(raw_candidates),
            authorized_chunks=len(sem_chunks) + len(bm25_chunks),
            raw_candidates=[
                {
                    "doc_id": c.get("doc_id"),
                    "section": c.get("section"),
                    "sensitivity": c.get("sensitivity"),
                    "allowed_roles": c.get("allowed_roles"),
                    "allowed_groups": c.get("allowed_groups"),
                    "similarity_score": c.get("similarity_score", 0)
                } for c in raw_candidates
            ],
            filtered_chunks=[
                {
                    "doc_id": c.get("doc_id"),
                    "section": c.get("section"),
                    "sensitivity": c.get("sensitivity"),
                    "allowed_roles": c.get("allowed_roles"),
                    "allowed_groups": c.get("allowed_groups"),
                    "retrieval_method": c.get("retrieval_method", "unknown"),
                    "chunk_num": c.get("chunk_num", 0),
                    "content": c.get("content", "")
                } for c in sem_chunks + bm25_chunks
            ],
            semantic_results=results["semantic"],
            bm25_results=results["bm25"],
            memory_tokens=memory_tokens,
            context_tokens=context_tokens,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            llm_calls=llm_calls,
            retrieval_latency_ms=retrieval_latency,
            context_build_latency_ms=context_build_latency,
            llm_latency_ms=llm_latency,
            total_latency_ms=total_latency
        )

    def query_sync(
        self,
        question: str,
        identity: QueryIdentity,
        k: int = 5,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> QueryResponse:
        import asyncio
        return asyncio.run(self.query(question, identity, k, history=history))


if __name__ == "__main__":
    import argparse
    import json
    
    parser = argparse.ArgumentParser(description="Test RAG retrieval pipeline")
    parser.add_argument("query", help="Question to ask")
    parser.add_argument("--user-id", required=True, help="User ID")
    parser.add_argument("--tenant-id", default="acme", help="Tenant ID")
    parser.add_argument("--role", required=True, choices=["member", "admin", "owner"])
    parser.add_argument("--clearance", type=int, required=True, choices=[0, 1, 2, 3])
    parser.add_argument("--groups", default="", help="Comma-separated groups")
    parser.add_argument("--k", type=int, default=5, help="Number of chunks per method (total 2*k)")
    parser.add_argument("--session", default="default", help="CLI memory session ID")
    parser.add_argument("--memory-k", type=int, default=3, help="Number of recent turns in sliding window")
    parser.add_argument("--reset-memory", action="store_true", help="Clear memory for this session before querying")
    parser.add_argument("--no-memory", action="store_true", help="Disable sliding-window memory for this run")
    parser.add_argument("--output", choices=["json", "pretty"], default="pretty")
    
    args = parser.parse_args()
    groups = [g.strip() for g in args.groups.split(",") if g.strip()] if args.groups else []
    
    identity = QueryIdentity(
        user_id=args.user_id,
        tenant_id=args.tenant_id,
        role=args.role,
        clearance=args.clearance,
        groups=groups
    )

    memory_store = CLISessionMemory(Path("rag/ingestion/output/cli_memory.db"))
    if args.reset_memory:
        memory_store.clear_session(args.tenant_id, args.user_id, args.session)

    history = []
    if not args.no_memory:
        history = memory_store.get_last_k_turns(
            args.tenant_id, args.user_id, args.session, args.clearance, k=args.memory_k
        )
    
    service = QueryService(
        Path("rag/ingestion/output/faiss_index"),
        Path("rag/ingestion/output/chunks.db")
    )
    response = service.query_sync(args.query, identity, k=args.k, history=history)

    if not args.no_memory:
        memory_store.append_turn(
            args.tenant_id, args.user_id, args.session, args.clearance, args.query, response.answer
        )
    
    result = {
        "query": args.query,
        "search_query": response.search_query,
        "session": args.session if not args.no_memory else None,
        "memory_turns": response.memory_turns,
        "identity": {
            "user_id": args.user_id,
            "tenant_id": args.tenant_id,
            "role": args.role,
            "clearance": args.clearance,
            "groups": groups
        },
        "k": args.k,
        "answer": response.answer,
        "citations": response.citations,
        "blocked_count": response.blocked_count,
        "tokens": {
            "memory": response.memory_tokens,
            "context": response.context_tokens,
            "prompt": response.prompt_tokens,
            "output": response.output_tokens,
            "total": response.prompt_tokens + response.output_tokens
        },
        "latency_ms": {
            "retrieval": round(response.retrieval_latency_ms, 2),
            "context_build": round(response.context_build_latency_ms, 2),
            "llm": round(response.llm_latency_ms, 2),
            "total": round(response.total_latency_ms, 2)
        },
        "retrieved": response.total_retrieved,
        "authorized": response.authorized_chunks,
        "blocked": response.blocked_count,
        "semantic_results": response.semantic_results,
        "bm25_results": response.bm25_results
    }
    
    if args.output == "json":
        print(json.dumps(result, indent=2, default=str))
    else:
        print("=" * 80)
        print(f"QUERY: {args.query}")
        if response.search_query and response.search_query != args.query:
            print(f"SEARCH QUERY (condensed): {response.search_query}")
        print("=" * 80)
        print(f"IDENTITY: user={args.user_id}, tenant={args.tenant_id}, role={args.role}, clearance={args.clearance}, groups={groups}")
        print("-" * 80)
        mem_turns = response.memory_turns or []
        print(f"MEMORY PROMPT (Last {len(mem_turns)}/{args.memory_k} turns | session={args.session} | Memory Tokens={response.memory_tokens}):")
        if not mem_turns:
            print("  (empty — first turn in session)")
        else:
            for idx, turn in enumerate(mem_turns, start=1):
                q_preview = turn.get("question", "").strip()
                a_full = turn.get("answer", "").strip()
                a_preview = a_full[:300] + ("..." if len(a_full) > 300 else "")
                print(f"  [Turn {idx}] User: {q_preview}")
                print(f"           Assistant: {a_preview}")
        print("-" * 80)
        print(f"ANSWER: {response.answer}")
        print("-" * 80)
        print(f"CITATIONS ({len(response.citations)}):")
        for c in response.citations:
            method = c.get('retrieval_method', 'unknown')
            chunk_num = c.get('chunk_num', c['id'])
            prefix = 'S' if method == 'semantic' else 'B'
            print(f"  [{prefix}{chunk_num}] doc={c['doc_id']}, section={c['section']}, sensitivity={c['sensitivity']}, method={method}")
        print("-" * 80)
        print(f"METRICS:")
        print(f"  Retrieved: {result['retrieved']} -> Authorized: {result['authorized']} (S:{response.semantic_results['count']} + B:{response.bm25_results['count']}) -> Blocked: {result['blocked_count']}")
        print(f"  Tokens: Memory={result['tokens']['memory']} | Context(KB)={result['tokens']['context']} | Prompt(Total)={result['tokens']['prompt']} | Output={result['tokens']['output']} | Total={result['tokens']['total']}")
        print(f"  Latency (ms): Retrieval={result['latency_ms']['retrieval']} | ContextBuild={result['latency_ms']['context_build']} | LLM={result['latency_ms']['llm']} | TOTAL={result['latency_ms']['total']}")
        print("-" * 80)
        print(f"SEMANTIC RESULTS ({response.semantic_results['count']}):")
        for chunk in response.semantic_results['chunks']:
            print(f"  [S{chunk['chunk_num']}] doc={chunk['doc_id']}, section={chunk['section']}, sensitivity={chunk['sensitivity']}, score={chunk.get('similarity_score', 0):.4f}")
            content_preview = chunk.get('content', '')[:500]
            print(f"      TEXT: {content_preview}{'...' if len(chunk.get('content', '')) > 500 else ''}")
        print("-" * 80)
        print(f"BM25 RESULTS ({response.bm25_results['count']}):")
        for chunk in response.bm25_results['chunks']:
            print(f"  [B{chunk['chunk_num']}] doc={chunk['doc_id']}, section={chunk['section']}, sensitivity={chunk['sensitivity']}, score={chunk.get('similarity_score', 0):.4f}")
            content_preview = chunk.get('content', '')[:500]
            print(f"      TEXT: {content_preview}{'...' if len(chunk.get('content', '')) > 500 else ''}")
        print("-" * 80)