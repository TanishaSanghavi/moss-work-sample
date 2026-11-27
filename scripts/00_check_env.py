"""Step 0: confirm your credentials and the SDK work, with the smallest possible call.

Run:  python scripts/00_check_env.py
"""
import asyncio
import importlib.metadata as md
import platform
import time

from common import Logger, creds, err_fields, ms_since, plain
from moss import MossInference


async def main():
    pid, key = creds()
    log = Logger("00_check_env")
    log.log("env", "versions", python=platform.python_version(), os=platform.platform(), moss_sdk=md.version("moss"))

    async with MossInference(pid, key, max_retries=0) as client:
        # 1) simplest call, no retrieval
        t0 = time.perf_counter()
        try:
            r = await client.responses.create(input="Reply with the single word: pong", retrieve=False, cache=False, max_output_tokens=20)
            log.log("smoke", "plain_call", ok=True, total_ms=ms_since(t0), text=getattr(r, "output_text", None),
                    model=r.model, status=r.status, request_id=r.request_id, usage=plain(r.usage))
        except Exception as e:  # noqa: BLE001
            log.log("smoke", "plain_call", total_ms=ms_since(t0), **err_fields(e))

        # 2) call WITHOUT indexes: docs say this searches every index in the project
        t0 = time.perf_counter()
        try:
            r = await client.responses.create(input="What products do you sell?", cache=False, max_output_tokens=80)
            log.log("smoke", "no_indexes_arg", ok=True, total_ms=ms_since(t0), text=getattr(r, "output_text", None), request_id=r.request_id)
        except Exception as e:  # noqa: BLE001
            log.log("smoke", "no_indexes_arg", total_ms=ms_since(t0), **err_fields(e))

        # 3) is the Tasks API enabled for this project? (cheap: a deliberately invalid create)
        t0 = time.perf_counter()
        try:
            t = await client.tasks.retrieve("task_does_not_exist")
            log.log("smoke", "tasks_probe", ok=True, task=plain(t))
        except Exception as e:  # noqa: BLE001
            # 404 not_found_error = Tasks reachable. 403 tasks_not_enabled = ask Ashvath/Sri to enable.
            log.log("smoke", "tasks_probe", total_ms=ms_since(t0), **err_fields(e))

    print("\nDone. Open the log file above and read it. Anything surprising is already a finding.")


asyncio.run(main())
