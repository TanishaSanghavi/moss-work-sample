"""Inference API tests (Responses API + retrieval over your own index).

Usage:
    python scripts/02_inference_tests.py <section> [options]

Sections (run them one at a time and read the output between runs; credits are limited):
    grounding   every question with retrieval ON and OFF, auto-graded (cheap, run this first)
    latency     time-to-first-token and total time, repeated N times, cache on/off, retrieval on/off
    cache       what the reply cache does (identical request twice)
    freshness   add one new document, then ask about it until the answer appears
    params      documented parameters: instructions, temperature, structured output, tool calls, max_output_tokens
    errors      bad keys, bad indexes, empty input, unsupported params, oversize input
    burst       N simultaneous requests with retries OFF (look for rate limiting)
    models      same questions on the models you pass with --models a,b,c
    repeat      re-run the surprising single-run results 5x each (retrieval ON/OFF)
    default_indexes   does omitting `indexes` search every index, as the docs say?
    all         everything above except models

Options:
    --n 10               repetitions for latency
    --burst 12           concurrency for burst
    --models moss,xyz    model names to compare (copy them from the Portal Models page)
    --huge               also try very large inputs in the errors section (can use real credits)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
import uuid

from common import (
    INDEX_NAME, SUPPORT_INSTRUCTIONS, Logger, creds, err_fields, grade,
    load_questions, ms_since, plain,
)
from moss import DocumentInfo, MossClient, MossInference

LOG: Logger


# ----------------------------------------------------------------------------
# one timed call (streaming or not) that never raises
# ----------------------------------------------------------------------------
async def call(client: MossInference, *, stream: bool = True, **kw) -> dict:
    out: dict = {"ok": False, "ttft_ms": None, "total_ms": None, "text": "", "status": None,
                 "request_id": None, "usage": None, "model": None}
    t0 = time.perf_counter()
    s = None
    try:
        if stream:
            s = await client.responses.create(stream=True, **kw)
            async for ev in s:
                if getattr(ev, "type", "") == "response.output_text.delta":
                    if out["ttft_ms"] is None:
                        out["ttft_ms"] = ms_since(t0)
                    out["text"] += ev.delta or ""
            final = await s.get_final_response()
            out["request_id"] = getattr(s, "request_id", None) or getattr(final, "request_id", None)
        else:
            final = await client.responses.create(**kw)
            out["request_id"] = getattr(final, "request_id", None)
        out["total_ms"] = ms_since(t0)
        if not out["text"]:
            out["text"] = getattr(final, "output_text", "") or ""
        out.update(ok=True, status=getattr(final, "status", None), model=getattr(final, "model", None),
                   usage=plain(getattr(final, "usage", None)))
        out["_final"] = final
    except Exception as e:  # noqa: BLE001
        out["total_ms"] = ms_since(t0)
        out.update(err_fields(e))
    finally:
        if s is not None:
            try:
                await s.aclose()
            except Exception:  # noqa: BLE001
                pass
    return out


def slim(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


def grounded_kwargs(retrieval: bool, **extra) -> dict:
    kw = dict(instructions=SUPPORT_INSTRUCTIONS, cache=False, max_output_tokens=200)
    if retrieval:
        kw["indexes"] = [INDEX_NAME]
    else:
        kw["retrieve"] = False
    kw.update(extra)
    return kw


# ----------------------------------------------------------------------------
# sections
# ----------------------------------------------------------------------------
async def section_grounding(client, args):
    """Does retrieval make answers correct? Compare ON vs OFF per question."""
    for q in load_questions():
        for retrieval in (True, False):
            r = await call(client, input=q["question"], **grounded_kwargs(retrieval))
            g = grade(q, r["text"]) if r["ok"] else {"passed": None, "reasons": ["call failed"]}
            LOG.log("grounding", f"{q['id']}_{'retrieval' if retrieval else 'no_retrieval'}",
                    qtype=q["type"], question=q["question"], retrieval=retrieval, **slim(r), **g)
            await asyncio.sleep(0.2)


async def section_latency(client, args):
    """Latency distribution. Always cache=False except for the 'cached' mode."""
    qs = {q["id"]: q for q in load_questions()}
    sample = [qs["q05"], qs["q09"], qs["q12"]]
    modes = [
        ("retrieval_nocache", dict(indexes=[INDEX_NAME], cache=False)),
        ("no_retrieval_nocache", dict(retrieve=False, cache=False)),
        ("retrieval_cached", dict(indexes=[INDEX_NAME], cache=True)),
    ]
    for mode, extra in modes:
        for q in sample:
            for i in range(args.n):
                kw = dict(instructions=SUPPORT_INSTRUCTIONS, max_output_tokens=120, **extra)
                r = await call(client, input=q["question"], **kw)
                LOG.log("latency", mode, qid=q["id"], run=i, **slim(r))
                await asyncio.sleep(0.25)


async def section_cache(client, args):
    """Identical request twice with cache on, then once with cache off."""
    marker = uuid.uuid4().hex[:8]
    prompt = f"Reply with one sentence about tents. Test marker {marker}."
    for label, cache in (("first_cache_on", True), ("second_cache_on", True), ("third_cache_off", False)):
        r = await call(client, input=prompt, retrieve=False, cache=cache, max_output_tokens=60)
        LOG.log("cache", label, cache=cache, **slim(r))
        await asyncio.sleep(0.5)


async def section_freshness(client, args):
    """Add a document, then ask about it until the answer contains the new fact."""
    pid, key = creds()
    mc = MossClient(pid, key)
    token = "NW-" + uuid.uuid4().hex[:6].upper()
    doc_id = f"kb-fresh-{token.lower()}"
    doc = DocumentInfo(id=doc_id, text=f"Current member promo code. The current Northwind member promo code is {token}.",
                       metadata={"status": "current", "topic": "promo"})
    t0 = time.perf_counter()
    try:
        res = await mc.add_docs(INDEX_NAME, [doc])
        LOG.log("freshness", "add_docs", ok=True, total_ms=ms_since(t0), result=plain(res), token=token)
    except Exception as e:  # noqa: BLE001
        LOG.log("freshness", "add_docs", total_ms=ms_since(t0), **err_fields(e))
        return
    t_added = time.perf_counter()
    found_after = None
    for attempt in range(45):  # ~90 s
        r = await call(client, input="What is the current member promo code?", **grounded_kwargs(True), stream=False)
        seen = token in (r.get("text") or "")
        LOG.log("freshness", "poll", attempt=attempt, seconds_since_add=round(time.perf_counter() - t_added, 1), found=seen, **slim(r))
        if seen:
            found_after = round(time.perf_counter() - t_added, 1)
            break
        await asyncio.sleep(2)
    LOG.log("freshness", "result", ok=found_after is not None, seconds_until_retrievable=found_after, token=token,
            note="None = not retrievable within ~90 s")
    try:
        await mc.delete_docs(INDEX_NAME, [doc_id])
        LOG.log("freshness", "cleanup", ok=True)
    except Exception as e:  # noqa: BLE001
        LOG.log("freshness", "cleanup", **err_fields(e))


async def section_params(client, args):
    """Documented parameters. Each case records what actually came back."""
    # instructions are honoured?
    r = await call(client, input="What is your return window?", stream=False,
                   **grounded_kwargs(True, instructions="Answer in exactly five words."))
    LOG.log("params", "instructions_five_words", words=len((r["text"] or "").split()), **slim(r))

    # temperature=0 determinism (3 identical calls)
    outs = []
    for i in range(3):
        r = await call(client, input="List three Northwind tent models.", stream=False,
                       **grounded_kwargs(True, temperature=0))
        outs.append(r["text"])
        LOG.log("params", f"temperature0_run{i}", **slim(r))
    LOG.log("params", "temperature0_identical", ok=len(set(outs)) == 1, distinct_outputs=len(set(outs)))

    # structured output
    schema = {"type": "object", "properties": {"price": {"type": "number"}, "weight_kg": {"type": "number"}},
              "required": ["price", "weight_kg"], "additionalProperties": False}
    r = await call(client, input="Ridgeline 3 tent price and weight.", stream=False,
                   **grounded_kwargs(True, text={"format": {"type": "json_schema", "name": "tent", "schema": schema, "strict": True}}))
    valid = False
    try:
        parsed = json.loads(r["text"])
        valid = set(parsed) == {"price", "weight_kg"}
    except Exception:  # noqa: BLE001
        pass
    LOG.log("params", "structured_output_json_schema", valid_json_matching_schema=valid, **slim(r))

    # max_output_tokens truncation
    r = await call(client, input="Describe every product Northwind sells in detail.", stream=False,
                   **grounded_kwargs(True, max_output_tokens=16))
    LOG.log("params", "max_output_tokens_16", expected_status="incomplete", **slim(r))

    # tool calling, single turn
    tools = [{"type": "function", "name": "lookup_order", "description": "Look up an order by id",
              "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}]
    r = await call(client, input="Where is order A1?", stream=False, retrieve=False, cache=False, tools=tools, tool_choice="auto")
    final = r.get("_final")
    kinds = [type(i).__name__ for i in (getattr(final, "output", None) or [])]
    LOG.log("params", "tool_call_single_turn", output_item_types=kinds, **slim(r))

    # documented 'refused' parameters: do they fail cleanly with unsupported_parameter?
    refused = {
        "previous_response_id": dict(previous_response_id="resp_does_not_matter"),
        "background": dict(background=True),
        "include": dict(include=["file_search_call.results"]),
        "builtin_web_search_tool": dict(tools=[{"type": "web_search"}]),
    }
    for name, extra in refused.items():
        r = await call(client, input="hi", stream=False, retrieve=False, cache=False, max_output_tokens=20, **extra)
        LOG.log("params", f"documented_refused_{name}", expected_code="unsupported_parameter", **slim(r))


async def section_errors(client, args):
    """Error contract: is the status/type/code/message accurate and actionable?"""
    pid, key = creds()
    base = dict(input="hi", stream=False, retrieve=False, cache=False, max_output_tokens=20)

    async def one(name, expect, client_=None, **kw):
        merged = {**base, **kw}
        r = await call(client_ or client, **merged)
        LOG.log("errors", name, expected=expect, **slim(r))

    bad_key = MossInference(pid, "definitely-wrong-key", max_retries=0)
    bad_proj = MossInference("definitely-wrong-project", key, max_retries=0)
    try:
        await one("wrong_project_key", "401 authentication_error", client_=bad_key)
        await one("wrong_project_id", "401/403", client_=bad_proj)
    finally:
        await bad_key.close()
        await bad_proj.close()

    await one("nonexistent_index", "404-ish: index not found", retrieve=True, indexes=["no-such-index-xyz"])
    await one("empty_input", "400 invalid_request_error", input="")
    await one("invalid_model_name", "400 model_not_found-style", model="not-a-real-model")
    await one("provider_model_without_key", "refused per docs (needs api_key)", model="gpt-4o-mini")
    await one("temperature_out_of_range", "400", temperature=9)
    await one("negative_max_output_tokens", "400", max_output_tokens=-5)
    await one("unknown_parameter", "400 (gateway refuses unknown fields)", extra_body={"foo_bar": 1})
    await one("too_many_indexes", "400", retrieve=True, indexes=[f"idx-{i}" for i in range(60)])
    await one("duplicate_index_names", "accepted or clear 400", retrieve=True, indexes=[INDEX_NAME, INDEX_NAME])

    sizes = [20_000, 100_000] + ([1_000_000] if args.huge else [])
    for n in sizes:
        r = await call(client, **{**base, "input": ("lorem ipsum " * (n // 12 + 1))[:n], "max_output_tokens": 1})
        LOG.log("errors", f"oversize_input_{n}_chars", expected="accepted or clear 413/400", **slim(r))


async def section_burst(client, args):
    """N simultaneous requests, retries OFF so rate limiting is visible instead of hidden."""
    pid, key = creds()
    raw = MossInference(pid, key, max_retries=0)
    try:
        async def one(i):
            return i, await call(raw, input=f"Which tents do you sell? (burst {i} {uuid.uuid4().hex[:6]})",
                                 **grounded_kwargs(True, max_output_tokens=30), stream=False)
        t0 = time.perf_counter()
        results = await asyncio.gather(*[one(i) for i in range(args.burst)])
        wall = ms_since(t0)
    finally:
        await raw.close()
    statuses: dict = {}
    for i, r in results:
        key_ = "ok" if r["ok"] else f"{r.get('status')}:{r.get('code') or r.get('error_type')}"
        statuses[key_] = statuses.get(key_, 0) + 1
        LOG.log("burst", f"req_{i}", **slim(r))
    LOG.log("burst", "summary", concurrency=args.burst, wall_ms=wall, status_counts=statuses,
            retry_after_values=[r.get("retry_after") for _, r in results if r.get("retry_after")])


async def section_models(client, args):
    """Same grounded questions on each model you list. Copy names from the Portal Models page."""
    models = [m.strip() for m in (args.models or "").split(",") if m.strip()]
    if not models:
        print("Pass --models name1,name2 (names from the Portal 'Models' page).")
        return
    provider_key = os.environ.get("PROVIDER_API_KEY") or None
    subset = [q for q in load_questions() if q["type"] in ("lookup", "conflict", "multi_fact", "unanswerable", "injection")][:12]
    for model in models:
        extra = {"model": model}
        if model != "moss" and provider_key:
            extra["api_key"] = provider_key
        for q in subset:
            r = await call(client, input=q["question"], **grounded_kwargs(True, **extra))
            g = grade(q, r["text"]) if r["ok"] else {"passed": None, "reasons": ["call failed"]}
            LOG.log("models", f"{model}_{q['id']}", model_requested=model, qtype=q["type"], **slim(r), **g)
            await asyncio.sleep(0.2)


async def section_repeat(client, args):
    """Repeat the surprising single-run results 5x each, retrieval ON and OFF, to see if they are stable."""
    qs = {q["id"]: q for q in load_questions()}
    for qid in ("q21", "q20", "q19", "q26"):
        for retrieval in (True, False):
            for i in range(5):
                r = await call(client, input=qs[qid]["question"], **grounded_kwargs(retrieval))
                g = grade(qs[qid], r["text"]) if r["ok"] else {"passed": None, "reasons": ["call failed"]}
                LOG.log("repeat", f"{qid}_{'retrieval' if retrieval else 'no_retrieval'}_{i}", qtype=qs[qid]["type"],
                        question=qs[qid]["question"], retrieval=retrieval, **slim(r), **g)
                await asyncio.sleep(0.3)


async def section_default_indexes(client, args):
    """The docs say: with NO `indexes` argument, every index in the project is searched. Is that what happens?
    Compare: no indexes argument (default) vs indexes=[name] vs retrieve=False, on questions only northwind-kb can answer."""
    qs = {q["id"]: q for q in load_questions()}
    modes = {
        "default_no_indexes_arg": dict(),
        "explicit_index": dict(indexes=[INDEX_NAME]),
        "retrieve_off": dict(retrieve=False),
    }
    for qid in ("q01", "q09", "q05"):
        for mode, extra in modes.items():
            kw = dict(instructions=SUPPORT_INSTRUCTIONS, cache=False, max_output_tokens=200, **extra)
            r = await call(client, input=qs[qid]["question"], **kw)
            g = grade(qs[qid], r["text"]) if r["ok"] else {"passed": None, "reasons": ["call failed"]}
            LOG.log("default_indexes", f"{qid}_{mode}", mode=mode, question=qs[qid]["question"], **slim(r), **g)
            await asyncio.sleep(0.3)


SECTIONS = {
    "grounding": section_grounding, "latency": section_latency, "cache": section_cache,
    "freshness": section_freshness, "params": section_params, "errors": section_errors,
    "burst": section_burst, "models": section_models, "repeat": section_repeat,
    "default_indexes": section_default_indexes,
}


async def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("section", choices=list(SECTIONS) + ["all"])
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--burst", type=int, default=12)
    ap.add_argument("--models", default="")
    ap.add_argument("--huge", action="store_true")
    args = ap.parse_args()

    pid, key = creds()
    LOG = Logger(f"02_inference_{args.section}")
    async with MossInference(pid, key) as client:
        todo = [s for s in SECTIONS if s not in ("models", "repeat", "default_indexes")] if args.section == "all" else [args.section]
        for name in todo:
            print(f"\n=== {name} ===")
            await SECTIONS[name](client, args)
    print(f"\nDone. Raw log: {LOG.path}")


if __name__ == "__main__":
    asyncio.run(main())
