#!/usr/bin/env python3
"""embedding-v2-backfill.py — dual-column embedding upgrade backfill (dream ICD Q5=B, Arthur 2026-06-19).

Re-embeds active agent_memories into a SECOND column `embedding_v2 vector(<dim>)` using a stronger model
(default bge-m3 1024d) on the node-x GB10 GPU, WITHOUT touching the live `embedding`(384) column or search.
This is the zero-downtime / no-half-migration path (Finch checkup risk): live search keeps using the old
column until an explicit atomic swap step (separate, after 100% v2 coverage + validation).

SAFE by construction:
  - additive DDL only (ADD COLUMN IF NOT EXISTS); never drops/rewrites `embedding`.
  - only writes rows where embedding_v2 IS NULL (resumable; idempotent).
  - read-only on everything search/dream depends on.

Usage (run on node-x, GPU box):
  bh .bh/scripts/memory/embedding-v2-backfill.py --model BAAI/bge-m3 --dim 1024 [--limit N] [--batch 64] [--dry-run]
  --dry-run: add column + report how many rows need backfill, embed nothing.

Swap step (NOT here, do after validation): update mem.py EMBEDDING_DIM + model default + repoint
  `embedding <=> ::vector(384)` SQL to embedding_v2; build idx_am_embedding_v2_hnsw; keep old col as fallback.
"""
import argparse
import os
import sys
import time

DB = os.environ.get("SKILL_PGDATABASE", "Work-memory")


def _connect():
    import psycopg2
    kw = dict(host=os.environ.get("PGHOST", "localhost"),
              port=int(os.environ.get("PGPORT", "5432")),
              dbname=DB, connect_timeout=10)
    u = os.environ.get("PGUSER", "").strip()
    if u:
        kw["user"] = u
    pw = os.environ.get("PGPASSWORD", "").strip()
    if pw:
        kw["password"] = pw
    return psycopg2.connect(**kw)


def _vec_literal(values) -> str:
    return "[" + ",".join(f"{float(x):.7f}" for x in values) + "]"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--dim", type=int, default=1024)
    ap.add_argument("--limit", type=int, default=0, help="0 = all remaining")
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = _connect()
    conn.autocommit = True
    with conn.cursor() as cur:
        # pgvector required
        cur.execute("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector')")
        if not cur.fetchone()[0]:
            print("FATAL: pgvector extension absent"); return 2
        # additive column (safe; never touches `embedding`)
        cur.execute(f"ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS embedding_v2 vector({args.dim})")
        cur.execute("SELECT count(*) FROM agent_memories WHERE deleted_at IS NULL AND embedding_v2 IS NULL")
        todo = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM agent_memories WHERE deleted_at IS NULL")
        total = cur.fetchone()[0]
    print(f"embedding_v2({args.dim}) column ready. backfill needed: {todo}/{total} active. model={args.model}")
    if args.dry_run:
        print("dry-run: no embedding performed."); return 0
    if todo == 0:
        print("100% coverage already — nothing to backfill."); return 0

    import torch
    from sentence_transformers import SentenceTransformer
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"loading {args.model} on {dev} ...")
    t0 = time.time()
    model = SentenceTransformer(args.model, device=dev)
    eff_dim = model.get_sentence_embedding_dimension()
    if eff_dim != args.dim:
        print(f"FATAL: model dim {eff_dim} != --dim {args.dim}; fix --dim/column"); return 2
    print(f"model loaded ({time.time()-t0:.1f}s, dim={eff_dim})")

    done = 0
    target = todo if args.limit == 0 else min(todo, args.limit)
    while done < target:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, content FROM agent_memories "
                "WHERE deleted_at IS NULL AND embedding_v2 IS NULL ORDER BY id LIMIT %s",
                (min(args.batch, target - done),))
            rows = cur.fetchall()
        if not rows:
            break
        texts = [f"{(t or '')}\n\n{(c or '')}" for _id, t, c in rows]
        embs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        with conn.cursor() as cur:
            for (mid, _t, _c), e in zip(rows, embs):
                cur.execute("UPDATE agent_memories SET embedding_v2 = %s::vector(%s) WHERE id = %s",
                            (_vec_literal(e.tolist() if hasattr(e, "tolist") else list(e)), args.dim, mid))
        done += len(rows)
        print(f"  backfilled {done}/{target} ({time.time()-t0:.0f}s)")
    print(f"DONE: embedding_v2 backfilled {done} rows with {args.model}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("ERR", str(e)[:300]); sys.exit(1)
