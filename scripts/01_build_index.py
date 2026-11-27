"""Step 1: create your own index from data/kb.jsonl and time it.

Run:  python scripts/01_build_index.py
Re-running deletes and recreates the index so results are repeatable.
"""
import asyncio
import time

from common import INDEX_NAME, Logger, creds, err_fields, load_kb, ms_since, plain
from moss import DocumentInfo, MossClient


async def main():
    pid, key = creds()
    log = Logger("01_build_index")
    docs = [DocumentInfo(id=d["id"], text=d["text"], metadata={k: str(v) for k, v in d["metadata"].items()}) for d in load_kb()]
    client = MossClient(pid, key)

    try:
        existing = await client.list_indexes()
        names = [getattr(i, "name", str(i)) for i in existing]
        log.log("index", "list_before", ok=True, indexes=names)
        if INDEX_NAME in names:
            t0 = time.perf_counter()
            await client.delete_index(INDEX_NAME)
            log.log("index", "delete_existing", ok=True, total_ms=ms_since(t0))
    except Exception as e:  # noqa: BLE001
        log.log("index", "list_or_delete", **err_fields(e))

    t0 = time.perf_counter()
    try:
        res = await client.create_index(INDEX_NAME, docs)
        log.log("index", "create_index", ok=True, total_ms=ms_since(t0), n_docs=len(docs), result=plain(res))
    except Exception as e:  # noqa: BLE001
        log.log("index", "create_index", total_ms=ms_since(t0), **err_fields(e))
        return

    try:
        info = await client.get_index(INDEX_NAME)
        log.log("index", "get_index", ok=True, info=plain(info))
    except Exception as e:  # noqa: BLE001
        log.log("index", "get_index", **err_fields(e))

    # Direct (non-LLM) retrieval check so we can separate "retrieval is wrong" from "the model is wrong".
    try:
        from moss import QueryOptions
        t0 = time.perf_counter()
        await client.load_index(INDEX_NAME)
        log.log("index", "load_index", ok=True, total_ms=ms_since(t0))
        for q in ["return window for boots", "shipping to Australia", "Ridgeline 3 weight"]:
            t0 = time.perf_counter()
            r = await client.query(INDEX_NAME, q, QueryOptions(top_k=3))
            log.log("index", "direct_query", ok=True, query=q, total_ms=ms_since(t0),
                    top=[(d.id, round(d.score, 3)) for d in r.docs])
    except Exception as e:  # noqa: BLE001
        log.log("index", "direct_query", **err_fields(e))


asyncio.run(main())
