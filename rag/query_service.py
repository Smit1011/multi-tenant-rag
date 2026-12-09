import time
import tiktoken
from typing import Dict, Any, AsyncIterator
from dataclasses import dataclass, asdict
from pathlib import Path
from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.ingestion.chunk_store import ChunkStore
from rag.retrieval.faiss_retriever import FAISSRetriever
from rag.retrieval.comparison_retriever import ComparisonRetriever
from rag.retrieval.context_builder import ContextBuilder
from rag.retrieval.content_resolver import ChunkContentResolver
from rag.retrieval.prompt_builder import build_prompt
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
    identity: Dict[str, Any] = None
    total_retrieved: int = 0
    authorized_chunks: int = 0
    raw_candidates: list = None
    filtered_chunks: list = None
    context_tokens: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 1
    retrieval_latency_ms: float = 0.0
    context_build_latency_ms: float = 0.0
    llm_latency_ms: float = 0.0
    total_latency_ms: float = 0.0

class QueryService:
    def __init__(self, index_dir: Path, chunks_db: Path):
        self.embedder = Embedder()
        self.comparison_retriever = ComparisonRetriever(index_dir, self.embedder)
        self.content_resolver = ChunkContentResolver(chunks_db)
        self.context_builder = ContextBuilder(content_resolver=self.content_resolver)
        self.llm_client = GroqClient()
        self.encoder = tiktoken.get_encoding("cl100k_base")

    async def query(self, question: str, identity: QueryIdentity, k: int = 5) -> QueryResponse:
        start_total = time.perf_counter()
        
        # 1. RETRIEVAL: Comparison (semantic + BM25)
        retrieval_start = time.perf_counter()
        results = self.comparison_retriever.retrieve(question, identity, k=k)
        retrieval_latency = (time.perf_counter() - retrieval_start) * 1000
        
        sem_chunks = results["semantic"]["chunks"]
        bm25_chunks = results["bm25"]["chunks"]
        total_blocked = results["semantic"]["blocked"] + results["bm25"]["blocked"]
        
        # Get raw candidates from FAISS for debugging
        query_vector = self.embedder.embed_single(question)
        raw_candidates = self.comparison_retriever.semantic_retriever.indexer.search(query_vector, k=50)
        
        if not sem_chunks and not bm25_chunks:
            total_latency = (time.perf_counter() - start_total) * 1000
            return QueryResponse(
                answer="I couldn't find a supported answer in the documents available to you.",
                citations=[],
                blocked_count=total_blocked,
                query=question,
                identity={
                    "user_id": identity.user_id,
                    "tenant_id": identity.tenant_id,
                    "role": identity.role,
                    "clearance": identity.clearance,
                    "groups": identity.groups
                },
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
                retrieval_latency_ms=retrieval_latency,
                total_latency_ms=total_latency
            )
        
        # 2. CONTEXT BUILD - Separated with method labels
        context_build_start = time.perf_counter()
        context, citation_map = self.context_builder.build_separated(sem_chunks, bm25_chunks)
        context_build_latency = (time.perf_counter() - context_build_start) * 1000
        
        context_tokens = len(self.encoder.encode(context))
        
        # 3. PROMPT BUILD
        prompt = build_prompt(context, question)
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
            identity={
                "user_id": identity.user_id,
                "tenant_id": identity.tenant_id,
                "role": identity.role,
                "clearance": identity.clearance,
                "groups": identity.groups
            },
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
            context_tokens=context_tokens,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
            llm_calls=1,
            retrieval_latency_ms=retrieval_latency,
            context_build_latency_ms=context_build_latency,
            llm_latency_ms=llm_latency,
            total_latency_ms=total_latency
        )

    def query_sync(self, question: str, identity: QueryIdentity, k: int = 5) -> QueryResponse:
        import asyncio
        return asyncio.run(self.query(question, identity, k))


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
    
    service = QueryService(
        Path("rag/ingestion/output/faiss_index"),
        Path("rag/ingestion/output/chunks.db")
    )
    response = service.query_sync(args.query, identity, k=args.k)
    
    result = {
        "query": args.query,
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
            "context": response.context_tokens,
            "prompt": response.prompt_tokens,
            "output": response.output_tokens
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
        print("=" * 80)
        print(f"IDENTITY: user={args.user_id}, tenant={args.tenant_id}, role={args.role}, clearance={args.clearance}, groups={groups}")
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
        print(f"  Tokens: Context={result['tokens']['context']} | Prompt={result['tokens']['prompt']} | Output={result['tokens']['output']}")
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