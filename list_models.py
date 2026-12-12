"""Print vision-capable OpenCode Go models as a table."""

import models


def _fmt_efforts(model: models.ModelInfo) -> str:
    return "/".join(model.efforts) if model.efforts else "-"


def _fmt_limit(model: models.ModelInfo) -> str:
    if model.monthly_limit_usd is None:
        return "-"
    return f"${model.monthly_limit_usd}"


def main() -> int:
    items = models.get_vision_models()
    if not items:
        print("No vision models found (catalog unavailable and no cache).")
        return 1

    items.sort(key=lambda item: item.id.lower())
    rows = [("id", "api", "efforts", "$/mo")]
    rows += [(item.id, item.api, _fmt_efforts(item), _fmt_limit(item)) for item in items]
    widths = [max(len(row[column]) for row in rows) for column in range(4)]

    for index, row in enumerate(rows):
        line = "  ".join(cell.ljust(widths[column]) for column, cell in enumerate(row))
        print(line.rstrip())
        if index == 0:
            print("  ".join("-" * width for width in widths))

    print(f"\n{len(items)} vision models")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
