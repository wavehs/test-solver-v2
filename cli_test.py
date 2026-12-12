"""Console client to test and compare models on a screenshot."""

import argparse
import logging
import sys
from pathlib import Path

from ai_client import get_answer, get_current_model


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send a screenshot to an OpenCode Go model and print the answer."
    )
    parser.add_argument("--model", help="model id (default: from config)")
    parser.add_argument("--effort", help="reasoning effort, e.g. none/low/high")
    parser.add_argument("--image", help="path to a screenshot (default: capture the screen)")
    parser.add_argument("--list", action="store_true", help="list vision models and exit")
    parser.add_argument("--repeat", type=int, default=1, help="repeat N times and report the average")
    return parser.parse_args(argv)


def _load_image(path: str | None) -> bytes:
    if path:
        return Path(path).expanduser().read_bytes()
    try:
        from screen_capture import capture_screen
    except Exception as exc:
        raise RuntimeError(f"screen capture unavailable ({exc}); pass --image PATH") from exc
    data = capture_screen()
    if hasattr(data, "getvalue"):
        data = data.getvalue()
    return bytes(data)


def main(argv=None) -> int:
    args = _parse_args(argv)
    from logging_setup import setup_logging

    setup_logging("cli")

    if args.list:
        from list_models import main as list_main

        return list_main()

    try:
        image = _load_image(args.image)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot read image: {exc}", file=sys.stderr)
        return 2

    repeats = max(1, args.repeat)
    times: list[int] = []
    last = None
    for index in range(repeats):
        result = get_answer(image, model=args.model, effort=args.effort)
        times.append(result.elapsed_ms)
        last = result
        print(f"run {index + 1}/{repeats}: {result.elapsed_ms} ms, error={result.error}")
        if repeats == 1 or index == repeats - 1:
            print(f"model: {result.model}")
            print(f"time: {result.elapsed_ms} ms")
            print(f"error: {result.error}")
            print("answer:")
            print(result.text)

    if repeats > 1:
        print(f"avg: {sum(times) / len(times):.0f} ms over {repeats} runs")

    return 0 if last is not None and last.error is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
