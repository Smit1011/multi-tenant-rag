"""RAGAS evaluation over a fixed, deduplicated golden dataset with durable checkpoint & stop-on-error resume."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import re
import shlex
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from dotenv import dotenv_values
from langchain_core.embeddings import Embeddings
from langchain_openai import ChatOpenAI
from ragas import EvaluationDataset, RunConfig, evaluate
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms import LangchainLLMWrapper
from ragas.metrics import (
    AnswerRelevancy,
    Faithfulness,
    LLMContextPrecisionWithReference,
    LLMContextRecall,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RAG_ROOT = Path(__file__).resolve().parents[2]
if str(RAG_ROOT) not in sys.path:
    sys.path.insert(0, str(RAG_ROOT))

from rag.ingestion.embedder import Embedder
from rag.query_service import QueryService
from rag.retrieval.acl_filter import QueryIdentity
from rag.retrieval.bm25_retriever import BM25Retriever
from rag.retrieval.comparison_retriever import ComparisonRetriever
from rag.retrieval.content_resolver import ChunkContentResolver

DEFAULT_INDEX_DIR = RAG_ROOT / "rag" / "ingestion" / "output" / "faiss_index"
DEFAULT_BM25_DIR = RAG_ROOT / "rag" / "ingestion" / "output" / "bm25_index"
DEFAULT_CHUNKS_DB = RAG_ROOT / "rag" / "ingestion" / "output" / "chunks.db"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "output"
DEFAULT_ENV_PATH = RAG_ROOT / ".env"
STATE_VERSION = 1
DEFAULT_MAX_CONSECUTIVE_ERRORS = 10

TEST_PAIRS = [
    (
        PROJECT_ROOT / "project_file" / "main_test.md",
        PROJECT_ROOT / "project_file" / "main_answer.md",
    ),
    (
        PROJECT_ROOT / "project_file" / "main_test_problem.md",
        PROJECT_ROOT / "project_file" / "main_answer_problem.md",
    ),
]

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_JUDGE_KEY = "GROQ_API_KEY_RAGAS"
DEFAULT_JUDGE_MODEL = "openai/gpt-oss-120b"
METRIC_COLUMNS = (
    "context_recall",
    "llm_context_precision_with_reference",
    "faithfulness",
    "answer_relevancy",
)


class ProjectEmbedderAdapter(Embeddings):
    """LangChain Embeddings adapter around rag.ingestion.embedder.Embedder."""

    def __init__(self, embedder: Embedder):
        self.embedder = embedder

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        vectors = self.embedder.embed(texts, show_progress=False)
        return vectors.tolist()

    def embed_query(self, text: str) -> List[float]:
        return self.embedder.embed_single(text).tolist()


def parse_markdown_table(path: Path) -> List[List[str]]:
    rows: List[List[str]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        parts = [p.strip() for p in line.split("|")[1:-1]]
        if parts and parts[0].isdigit():
            rows.append(parts)
    return rows


def parse_identity_from_command(cmd: str) -> QueryIdentity:
    args = shlex.split(cmd.strip("`"))

    def get_arg(flag: str, default: str = "") -> str:
        if flag in args:
            idx = args.index(flag)
            if idx + 1 < len(args):
                return args[idx + 1]
        return default

    groups_raw = get_arg("--groups", "")
    groups = [g.strip() for g in groups_raw.split(",") if g.strip()]
    return QueryIdentity(
        user_id=get_arg("--user-id", "eval-user"),
        tenant_id=get_arg("--tenant-id", "acme"),
        role=get_arg("--role", "member"),
        clearance=int(get_arg("--clearance", "0")),
        groups=groups,
    )


def normalize_question(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().lower())


def load_deduplicated_auth_dataset() -> List[Dict[str, Any]]:
    """Combine AUTH rows from main_test.md + main_test_problem.md, attach saved answers, and deduplicate."""
    seen: Dict[str, Dict[str, Any]] = {}

    for test_path, answer_path in TEST_PAIRS:
        test_rows = parse_markdown_table(test_path)
        ans_rows = {int(r[0]): r for r in parse_markdown_table(answer_path)}

        for row in test_rows:
            if len(row) < 10 or row[1] != "AUTH":
                continue
            num = int(row[0])
            question = row[2]
            filename = row[4]
            section = row[6]
            department = row[7]
            command = row[8]
            expected = row[9]

            ans_row = ans_rows.get(num)
            saved_answer = ans_row[3] if ans_row and len(ans_row) > 3 else ""

            key = normalize_question(question)
            if key in seen:
                continue

            ident = parse_identity_from_command(command)
            seen[key] = {
                "key": key,
                "source_file": test_path.name,
                "source_num": num,
                "user_input": question,
                "reference": expected,
                "saved_response": saved_answer,
                "filename": filename,
                "section": section,
                "department": department,
                "identity": {
                    "user_id": ident.user_id,
                    "tenant_id": ident.tenant_id,
                    "role": ident.role,
                    "clearance": ident.clearance,
                    "groups": ident.groups,
                },
            }

    return sorted(seen.values(), key=lambda x: (x["identity"]["tenant_id"], x["department"], x["user_input"]))


def build_fixed_golden_sample(
    all_rows: List[Dict[str, Any]],
    sample_size: Optional[int],
    seed: int,
    golden_path: Path,
) -> List[Dict[str, Any]]:
    """Pick a deterministic random sample (or all rows) and save it as the fixed golden dataset."""
    if sample_size is None or sample_size >= len(all_rows):
        chosen = list(all_rows)
    else:
        rng = random.Random(seed)
        chosen = rng.sample(all_rows, sample_size)
        chosen.sort(key=lambda x: (x["identity"]["tenant_id"], x["department"], x["user_input"]))

    golden_path.parent.mkdir(parents=True, exist_ok=True)
    golden_path.write_text(json.dumps(chosen, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return chosen


def load_state(state_path: Path, config_hash: str) -> Dict[str, Any]:
    if not state_path.exists():
        return {"version": STATE_VERSION, "config_hash": config_hash, "results": {}}

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Checkpoint is invalid JSON: {state_path}: {error}") from error

    if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
        raise RuntimeError(f"Unsupported checkpoint format in {state_path}")
    if state.get("config_hash") != config_hash:
        raise RuntimeError(
            f"Golden dataset or eval config changed since {state_path.name} was created. "
            f"Back up or remove {state_path} to start a fresh run."
        )
    if not isinstance(state.get("results"), dict):
        raise TypeError(f"Checkpoint results are invalid: {state_path}")
    return state


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(state_path)


def build_judge_llm(env_vars: Dict[str, Optional[str]], key_name: str, model: str) -> LangchainLLMWrapper:
    api_key = env_vars.get(key_name) or os.getenv(key_name)
    if not api_key:
        raise RuntimeError(f"Missing Groq API key '{key_name}' in {DEFAULT_ENV_PATH}")

    llm = ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=GROQ_BASE_URL,
        temperature=0,
    )
    return LangchainLLMWrapper(llm)


def retrieve_for_item(
    item: Dict[str, Any],
    k: int,
    resolver: ChunkContentResolver,
    query_service: Optional[QueryService],
    bm25_retriever: Optional[BM25Retriever],
    retriever: Optional[ComparisonRetriever],
) -> tuple[List[str], str]:
    ident_dict = item["identity"]
    ident = QueryIdentity(
        user_id=ident_dict["user_id"],
        tenant_id=ident_dict["tenant_id"],
        role=ident_dict["role"],
        clearance=ident_dict["clearance"],
        groups=ident_dict["groups"],
    )

    if query_service is not None:
        resp = asyncio.run(query_service.query(item["user_input"], ident, k=k))
        chunks = resp.filtered_chunks or []
        answer = resp.answer
    elif bm25_retriever is not None:
        bm25_chunks, _ = bm25_retriever.retrieve(item["user_input"], ident, k=k)
        chunks = resolver.enrich(bm25_chunks)
        answer = item["saved_response"]
    else:
        assert retriever is not None
        res = retriever.retrieve(item["user_input"], ident, k=k)
        combined = res["semantic"]["chunks"] + res["bm25"]["chunks"]
        chunks = resolver.enrich(combined)
        answer = item["saved_response"]

    seen_ids = set()
    contexts: List[str] = []
    for c in chunks:
        cid = c.get("doc_id")
        if cid and cid in seen_ids:
            continue
        if cid:
            seen_ids.add(cid)
        text = (c.get("content") or "").strip()
        if text:
            contexts.append(text)

    return contexts, answer


def write_reports(
    samples: List[Dict[str, Any]],
    results: Dict[str, Dict[str, Any]],
    args: argparse.Namespace,
) -> None:
    completed_rows = [
        results[item["key"]]
        for item in samples
        if results.get(item["key"], {}).get("status") == "completed"
    ]
    if not completed_rows:
        return

    df = pd.DataFrame(completed_rows)
    DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = DEFAULT_OUTPUT_DIR / "ragas_results.csv"
    df.to_csv(csv_path, index=False)

    metric_cols = [c for c in METRIC_COLUMNS if c in df.columns]
    summary = {
        "total_golden": len(samples),
        "total_evaluated": len(df),
        "errors_remaining": sum(1 for item in samples if results.get(item["key"], {}).get("status") == "error"),
        "judge_model": args.model,
        "bm25_only": args.bm25_only,
        "overall": {c: round(float(df[c].mean()), 4) for c in metric_cols},
        "by_tenant": {
            t: {c: round(float(g[c].mean()), 4) for c in metric_cols}
            for t, g in df.groupby("tenant_id")
        },
        "by_department": {
            d: {c: round(float(g[c].mean()), 4) for c in metric_cols}
            for d, g in df.groupby("department")
        },
    }
    summary_path = DEFAULT_OUTPUT_DIR / "ragas_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def report_progress(samples: List[Dict[str, Any]], results: Dict[str, Dict[str, Any]]) -> None:
    completed = sum(1 for item in samples if results.get(item["key"], {}).get("status") == "completed")
    failed = sum(1 for item in samples if results.get(item["key"], {}).get("status") == "error")
    pending = len(samples) - completed - failed
    print(f"Progress: {completed}/{len(samples)} evaluated; {failed} errors to retry; {pending} pending.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run RAGAS evaluation on fixed deduplicated golden dataset.")
    parser.add_argument("--sample-size", type=int, default=25, help="Fixed random sample size (default: 25)")
    parser.add_argument("--all", action="store_true", help="Evaluate all deduplicated AUTH questions")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for fixed golden sample (default: 42)")
    parser.add_argument("--k", type=int, default=5, help="Top-k per retriever (default: 5)")
    parser.add_argument("--bm25-only", action="store_true", help="Use BM25 only (skip FAISS & AnswerRelevancy)")
    parser.add_argument("--live", action="store_true", help="Call QueryService live instead of saved answers")
    parser.add_argument("--key-name", default=DEFAULT_JUDGE_KEY, help=f"Env key in .env (default: {DEFAULT_JUDGE_KEY})")
    parser.add_argument("--model", default=DEFAULT_JUDGE_MODEL, help=f"Groq judge model (default: {DEFAULT_JUDGE_MODEL})")
    parser.add_argument("--max-workers", type=int, default=2, help="RAGAS RunConfig max_workers (default: 2)")
    parser.add_argument(
        "--max-consecutive-errors",
        type=int,
        default=DEFAULT_MAX_CONSECUTIVE_ERRORS,
        help=f"Stop after this many consecutive errors (default: {DEFAULT_MAX_CONSECUTIVE_ERRORS})",
    )
    parser.add_argument("--status-only", action="store_true", help="Show checkpoint progress without running")
    args = parser.parse_args()

    if args.max_consecutive_errors < 1:
        parser.error("--max-consecutive-errors must be at least 1")

    env_vars = dotenv_values(DEFAULT_ENV_PATH)
    all_rows = load_deduplicated_auth_dataset()
    golden_path = DEFAULT_OUTPUT_DIR / "golden_dataset.json"
    state_path = DEFAULT_OUTPUT_DIR / "ragas_state.json"

    sample_size = None if args.all else args.sample_size
    samples = build_fixed_golden_sample(all_rows, sample_size, args.seed, golden_path)

    config_sig = json.dumps(
        {
            "keys": [s["key"] for s in samples],
            "k": args.k,
            "bm25_only": args.bm25_only,
            "live": args.live,
        },
        sort_keys=True,
    )
    config_hash = hashlib.sha256(config_sig.encode("utf-8")).hexdigest()

    state = load_state(state_path, config_hash)
    results = state["results"]
    print(f"Golden dataset: {len(samples)} unique AUTH questions (from {len(all_rows)} deduplicated) -> {golden_path}")
    report_progress(samples, results)

    if args.status_only:
        print(f"Checkpoint: {state_path}")
        return 0

    to_run = [item for item in samples if results.get(item["key"], {}).get("status") != "completed"]
    if not to_run:
        write_reports(samples, results, args)
        print("All golden questions already evaluated.")
        return 0

    resolver = ChunkContentResolver(DEFAULT_CHUNKS_DB)
    query_service = None
    bm25_retriever = None
    retriever = None

    if args.live and not args.bm25_only:
        query_service = QueryService(DEFAULT_INDEX_DIR, DEFAULT_CHUNKS_DB)
    elif args.bm25_only:
        bm25_retriever = BM25Retriever(DEFAULT_BM25_DIR)
    else:
        embedder = Embedder()
        retriever = ComparisonRetriever(DEFAULT_INDEX_DIR, embedder)

    judge_llm = build_judge_llm(env_vars, args.key_name, args.model)
    metrics = [
        LLMContextRecall(),
        LLMContextPrecisionWithReference(),
        Faithfulness(),
    ]
    embeddings = None
    if not args.bm25_only:
        embeddings = LangchainEmbeddingsWrapper(ProjectEmbedderAdapter(Embedder()))
        metrics.append(AnswerRelevancy())

    run_config = RunConfig(max_workers=args.max_workers, max_retries=3, timeout=120)
    consecutive_errors = 0

    for idx, item in enumerate(to_run, start=1):
        print(f"\n[{idx}/{len(to_run)}] ({item['identity']['tenant_id']}/{item['department']}): {item['user_input'][:80]}")
        try:
            contexts, answer = retrieve_for_item(
                item,
                k=args.k,
                resolver=resolver,
                query_service=query_service,
                bm25_retriever=bm25_retriever,
                retriever=retriever,
            )

            single_ds = EvaluationDataset.from_list(
                [
                    {
                        "user_input": item["user_input"],
                        "retrieved_contexts": contexts,
                        "response": answer,
                        "reference": item["reference"],
                    }
                ]
            )
            res = evaluate(
                dataset=single_ds,
                metrics=metrics,
                llm=judge_llm,
                embeddings=embeddings,
                run_config=run_config,
            )
            row_scores = res.to_pandas().iloc[0].to_dict()

            # Check if every metric returned NaN (e.g. silent API/embedding failure inside RAGAS)
            metric_vals = [row_scores.get(c) for c in METRIC_COLUMNS if c in row_scores]
            if metric_vals and all(v is None or (isinstance(v, float) and math.isnan(v)) for v in metric_vals):
                raise RuntimeError("All RAGAS metrics returned NaN (judge or embedding API failure)")

            record = {
                "status": "completed",
                "user_input": item["user_input"],
                "reference": item["reference"],
                "response": answer,
                "retrieved_contexts": contexts,
                "tenant_id": item["identity"]["tenant_id"],
                "department": item["department"],
                "filename": item["filename"],
                "source_file": item["source_file"],
                "source_num": item["source_num"],
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            for col in METRIC_COLUMNS:
                if col in row_scores:
                    val = row_scores[col]
                    record[col] = None if (val is None or (isinstance(val, float) and math.isnan(val))) else float(val)

            results[item["key"]] = record
            consecutive_errors = 0
            print("  Scores:", {c: round(record[c], 3) if record.get(c) is not None else None for c in METRIC_COLUMNS if c in record})

        except Exception as error:
            consecutive_errors += 1
            results[item["key"]] = {
                "status": "error",
                "user_input": item["user_input"],
                "error": str(error)[:1500],
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            print(f"  ERROR ({consecutive_errors}/{args.max_consecutive_errors} consecutive): {str(error)[:250]}")

        state["results"] = results
        save_state(state_path, state)
        write_reports(samples, results, args)
        report_progress(samples, results)

        if consecutive_errors >= args.max_consecutive_errors:
            print(
                f"\nStopped after {consecutive_errors} consecutive errors. "
                "Completed rows are checkpointed; re-run this script to resume remaining rows."
            )
            print(f"Checkpoint: {state_path}")
            return 2

    failed = sum(1 for item in samples if results.get(item["key"], {}).get("status") == "error")
    print(f"\nRun finished. {failed} row(s) remain marked for retry.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
