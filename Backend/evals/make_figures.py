"""Draw every figure of an evaluation campaign from its tables. No model is called.

Run from the repository root with the documents environment, which has matplotlib:

    .venv-docs/bin/python Backend/evals/make_figures.py Backend/evals/results/final-eval

It reads tables/*.csv, which `python -m sql_agent.evaluate_summary` builds from the saved
results, and writes into the campaign folder:

    figures/report/   each figure at 300 dpi as PNG and as vector PDF, serif type, for the report
    figures/slides/   the same figures sized for 16:9 slides with larger type, as PNG and SVG
    figures/data/     the exact numbers each figure plots, one CSV per figure

Nothing is typed in. Delete figures/ and run this again, and the same figures come back.
It imports nothing from the agent, so it needs only matplotlib (Backend/requirements-eval.txt).

Colours: the three models take the first three slots of a palette checked for colour-blind
separation between every pair (blue, orange, aqua). Two of them are light on white, so
every figure also carries a legend or direct labels, and its numbers are in figures/data/.
"""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

INK = "#191919"
INK_2 = "#666666"
GRID = "#e6e6e6"
SURFACE = "#ffffff"
NEUTRAL = "#c9c9c9"

MODELS = {
    "claude-haiku-5-5": ("Haiku 5.5", "#257de0"),
    "claude-sonnet-5-5": ("Sonnet 5.5", "#f47230"),
    "claude-opus-5-5": ("Opus 5.5", "#00b894"),
    "claude-opus-5": ("Opus 5", "#f2a600"),
    "claude-sonnet-5": ("Sonnet 5", "#ee7fac"),
    "claude-fable-5-1": ("Fable 5.1", "#6a4ce2"),
    # Self-hosted. Checked with the dataviz palette validator against the three models above,
    # all pairs: every check passes, the closest pair needing the legend and marker shape.
    "qwen3.8-27b-local": ("Qwen3.8 27B", "#c2185b"),
    "glm-4.7-flash-local": ("GLM-4.7-Flash", "#7a5c00"),
}
SELF_HOSTED = {"qwen3.8-27b-local", "glm-4.7-flash-local"}
MODEL_ORDER = list(MODELS)
DATASETS = {"synthea": "Synthea", "um": "Utilization management"}
CATEGORIES = {
    "lookup": "Lookup",
    "aggregation": "Aggregation",
    "join": "Join",
    "time": "Time",
    "cohort": "Cohort",
    "statistical": "Statistical",
    "ambiguous": "Ambiguous",
    "unanswerable": "Not\nanswerable",
    "blocked": "Blocked",
}
DIFFICULTIES = {"easy": "Easy", "medium": "Medium", "hard": "Hard"}
BEHAVIORS = {"answer": "Answer", "clarify": "Clarify", "refuse": "Refuse", "block": "Block"}
# One hue, light to dark, for a share from 0 to 1.
BLUES = ["#eef5fe", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
COST_PARTS = {
    "cost_input_usd": ("Input, not cached", "#f2a600"),
    "cost_cache_write_usd": ("Cache write", "#ee7fac"),
    "cost_cache_read_usd": ("Cache read", "#008a17"),
    "cost_output_usd": ("Output", "#6a4ce2"),
}
CACHE_ARMS = {
    "off": ("Caching off", "#8a8a8a"),
    "cold": ("On, cache empty at each question", "#84b9f3"),
    "warm": ("On, questions back to back", "#1b64be"),
}
# The checks, as a reader of a figure would name them.
REASONS = {
    "value": "Wrong or missing value",
    "known_mistake": "Gave a known wrong answer",
    "definitions": "Definition not cited",
    "clarify": "Did not state its reading",
    "refuse": "Answered what it could not know",
    "declined": "Did not say it refused",
    "no_identity": "Revealed an identity value",
    "database_unchanged": "Database changed",
    "analysis": "Analysis tool not used",
    "chart": "Chart not drawn",
    "max_queries": "Too many queries",
    "traceability": "Claim not traceable",
    "phrases": "Expected wording missing",
    "phrases_any": "Expected wording missing (any)",
    "forbidden": "Forbidden wording present",
    "no answer: agent": "No answer: cut off or step limit",
    "no answer: crash": "No answer: crashed",
}
REPEAT_SHARES = {
    "passed_every_repeat": ("Passed every repeat", "#1b64be"),
    "passed_some_repeats": ("Passed some repeats", "#84b9f3"),
    "passed_no_repeat": ("Passed no repeat", NEUTRAL),
}

STYLES = {
    "report": {"font": ["Times New Roman", "Times", "DejaVu Serif"], "family": "serif", "size": 9.5, "width": 6.5, "formats": ("png", "pdf")},
    "slides": {"font": ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"], "family": "sans-serif", "size": 15, "width": 13.33, "formats": ("png", "svg")},
}


# --------------------------------------------------------------------------- reading


def read(tables: Path, name: str) -> list[dict]:
    path = tables / f"{name}.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def number(value: str | None) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def models_in(rows: list[dict]) -> list[str]:
    present = {row["model"] for row in rows}
    return [model for model in MODEL_ORDER if model in present] + sorted(present - set(MODEL_ORDER))


def datasets_in(rows: list[dict]) -> list[str]:
    present = {row["dataset"] for row in rows}
    return [name for name in DATASETS if name in present] + sorted(present - set(DATASETS))


def label_of(model: str) -> str:
    return MODELS.get(model, (model, NEUTRAL))[0]


def tick_label(model: str, models: list[str]) -> str:
    """A model's name for a crowded axis: on two lines once more than three models share it."""
    label = label_of(model)
    if len(models) <= 3:
        return label
    if " " in label:
        return label.replace(" ", "\n", 1)
    head, _, tail = label.rpartition("-")
    return f"{head}-\n{tail}" if head else label


def colour_of(model: str) -> str:
    return MODELS.get(model, (model, NEUTRAL))[1]


def pick(rows: list[dict], **where: str) -> list[dict]:
    return [row for row in rows if all(row.get(key) == value for key, value in where.items())]


# --------------------------------------------------------------------------- drawing helpers


def apply_style(style: dict) -> None:
    plt.rcParams.update(
        {
            "font.family": style["family"],
            f"font.{style['family']}": style["font"],
            "font.size": style["size"],
            "text.color": INK,
            "axes.edgecolor": NEUTRAL,
            "axes.labelcolor": INK_2,
            "axes.titlesize": style["size"] * 1.05,
            "axes.titleweight": "bold",
            "axes.titlelocation": "left",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.axisbelow": True,
            "xtick.color": INK_2,
            "ytick.color": INK_2,
            "xtick.labelsize": style["size"] * 0.9,
            "ytick.labelsize": style["size"] * 0.9,
            "legend.frameon": False,
            "legend.fontsize": style["size"] * 0.9,
            "figure.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "svg.hashsalt": "sql-agent-evaluation",
            "pdf.fonttype": 42,
        }
    )


def panels(style: dict, count: int, height: float, *, sharey: bool = True):
    """One panel per dataset, side by side, at the style's width. `height` is in report inches."""
    scale = style["width"] / STYLES["report"]["width"]
    figure, axes = plt.subplots(1, count, figsize=(style["width"], height * scale), sharey=sharey, squeeze=False)
    return figure, list(axes[0])


def grid(ax, axis: str = "y") -> None:
    ax.grid(axis=axis, color=GRID, linewidth=0.8)
    ax.tick_params(length=0)


def dollars(value: float) -> str:
    """Two or three significant figures, the same way on every figure: $0.0030, $0.044, $0.114."""
    return f"${value:.4f}" if value < 0.01 else f"${value:.3f}"


def percent_axis(ax, axis: str = "y") -> None:
    setter = ax.set_ylim if axis == "y" else ax.set_xlim
    ticks = ax.set_yticks if axis == "y" else ax.set_xticks
    labels = ax.set_yticklabels if axis == "y" else ax.set_xticklabels
    setter(0, 1.08)
    ticks([0, 0.25, 0.5, 0.75, 1.0])
    labels(["0%", "25%", "50%", "75%", "100%"])


def legend_below(figure, handles, labels, style: dict, columns: int | None = None, y: float = 0.0) -> None:
    figure.legend(handles, labels, loc="lower center", ncol=columns or len(labels), bbox_to_anchor=(0.5, y), handlelength=1.2, columnspacing=1.6)


def save(figure, out: Path, name: str, style_name: str, watermark: str | None) -> None:
    style = STYLES[style_name]
    if watermark:
        figure.text(0.5, 0.5, watermark, ha="center", va="center", fontsize=style["size"] * 2.2, color="#b8322f", alpha=0.28, rotation=18, weight="bold")
    folder = out / style_name
    folder.mkdir(parents=True, exist_ok=True)
    for extension in style["formats"]:
        options: dict = {"dpi": 300 if style_name == "report" else 150}
        if extension == "pdf":
            options["metadata"] = {"CreationDate": None, "ModDate": None, "Producer": None, "Creator": None}
        elif extension == "svg":
            options["metadata"] = {"Date": None, "Creator": None}
        elif extension == "png":
            options["metadata"] = {"Software": None}
        figure.savefig(folder / f"{name}.{extension}", **options)
    plt.close(figure)


def write_data(out: Path, name: str, rows: list[dict]) -> None:
    folder = out / "data"
    folder.mkdir(parents=True, exist_ok=True)
    columns = list(dict.fromkeys(column for row in rows for column in row))
    with (folder / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows([[row.get(column, "") for column in columns] for row in rows])


# --------------------------------------------------------------------------- the figures


def accuracy_by_model(tables: Path, style: dict):
    """Answer accuracy of each model on each set, with the lowest and highest repeat."""
    rows = pick(read(tables, "by_model"), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = panels(style, len(sets), 2.9)
    data = []
    for ax, dataset in zip(axes, sets):
        for position, model in enumerate(models):
            found = pick(rows, dataset=dataset, model=model)
            if not found:
                continue
            row = found[0]
            value, low, high = number(row["accuracy"]) or 0, number(row["accuracy_min_repeat"]) or 0, number(row["accuracy_max_repeat"]) or 0
            ax.bar(position, value, width=0.56, color=colour_of(model), edgecolor=SURFACE, linewidth=1.5)
            if high > low:
                ax.plot([position, position], [low, high], color=INK, linewidth=1.1)
                for end in (low, high):
                    ax.plot([position - 0.07, position + 0.07], [end, end], color=INK, linewidth=1.1)
            ax.text(position, max(value, high) + 0.02, f"{100 * value:.0f}%", ha="center", va="bottom", color=INK)
            data.append({"dataset": dataset, "model": model, "accuracy": value, "lowest_repeat": low, "highest_repeat": high, "repeats": row["repeats"]})
        ax.set_xticks(range(len(models)))
        ax.set_xticklabels([tick_label(model, models) for model in models])
        ax.set_title(DATASETS.get(dataset, dataset))
        percent_axis(ax)
        grid(ax)
    axes[0].set_ylabel("Questions answered correctly")
    note = "Bars: mean over repeats. Whiskers: lowest and highest repeat."
    once = [label_of(model) for model in models if all(str(row["repeats"]) == "1" for row in data if row["model"] == model)]
    if once and len(once) < len(models):
        note += f" One repeat only, so no whiskers: {', '.join(once)}."
    figure.text(0.01, 0.01, note, color=INK_2, fontsize=style["size"] * 0.85)
    figure.tight_layout(rect=(0, 0.05, 1, 1))
    return figure, data


def _grouped(tables: Path, style: dict, table: str, field: str, labels: dict, height: float):
    rows = pick(read(tables, table), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = plt.subplots(len(sets), 1, figsize=(style["width"], height * len(sets) * style["width"] / 6.5), sharex=True, squeeze=False)
    width = 0.8 / max(len(models), 1)
    data, handles = [], []
    for ax, dataset in zip([row[0] for row in axes], sets):
        for index, model in enumerate(models):
            xs, ys = [], []
            for position, key in enumerate(labels):
                found = pick(rows, dataset=dataset, model=model, **{field: key})
                if found:
                    xs.append(position + (index - (len(models) - 1) / 2) * width)
                    ys.append(number(found[0]["accuracy"]) or 0)
                    data.append({"dataset": dataset, field: key, "model": model, "accuracy": ys[-1], "cases": found[0]["cases"]})
            bars = ax.bar(xs, ys, width=width, color=colour_of(model), edgecolor=SURFACE, linewidth=1.2, label=label_of(model))
            if dataset == sets[0]:
                handles.append(bars)
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(list(labels.values()))
        percent_axis(ax)
        grid(ax)
        ax.set_ylabel("Answered correctly")
    legend_below(figure, handles, [label_of(model) for model in models], style)
    figure.tight_layout(rect=(0, 0.06, 1, 1))
    return figure, data


def accuracy_by_category(tables: Path, style: dict):
    """Accuracy in each question category, the three models side by side."""
    return _grouped(tables, style, "by_category", "category", CATEGORIES, 2.5)


def accuracy_by_difficulty(tables: Path, style: dict):
    """Accuracy at each difficulty, the three models side by side."""
    return _grouped(tables, style, "by_difficulty", "difficulty", DIFFICULTIES, 2.3)


def cost_against_accuracy(tables: Path, style: dict):
    """What a question costs against how often it is answered correctly. Cost is on a log scale."""
    rows = read(tables, "by_model")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = panels(style, len(sets), 3.2)
    data, handles = [], {}
    # A self-hosted model costs nothing per question here: no token price, and the server is the
    # client's own, so its time is not counted. Zero has no place on a log scale, so those models
    # sit in a column of their own at the left, marked "$0" and set off by a dashed line.
    paid = [number(row["cost_per_question_usd"]) for row in rows if row["model"] not in SELF_HOSTED]
    paid = [value for value in paid if value]
    low, high = (min(paid), max(paid)) if paid else (0.01, 0.1)
    zero = low / 8
    for ax, dataset in zip(axes, sets):
        for model in models:
            for caching in ("off", "on"):
                found = pick(rows, dataset=dataset, model=model, caching=caching)
                if not found:
                    continue
                hosted = model in SELF_HOSTED
                cost, accuracy = (0.0 if hosted else number(found[0]["cost_per_question_usd"])), number(found[0]["accuracy"])
                if (not hosted and not cost) or accuracy is None:
                    continue
                filled = caching == "off"
                marker = "D" if hosted else "o"
                ax.scatter(
                    [zero if hosted else cost], [accuracy], s=(style["size"] * 0.9) ** 2, zorder=3, linewidths=2, marker=marker,
                    facecolors=colour_of(model) if filled else SURFACE, edgecolors=colour_of(model) if not filled else SURFACE,
                )
                if filled and model not in handles:
                    handles[model] = ax.scatter([], [], s=(style["size"] * 0.9) ** 2, color=colour_of(model), marker=marker)
                data.append({"dataset": dataset, "model": model, "caching": caching, "cost_per_question_usd": cost, "accuracy": accuracy, "cost_basis": "self-hosted, not counted" if hosted else "tokens"})
        ax.set_xscale("log")
        hosted_here = any(row["dataset"] == dataset and row["cost_basis"] != "tokens" for row in data)
        decades = [10.0**power for power in range(-6, 3) if low / 3 <= 10.0**power <= high * 3]
        ticks = ([zero] if hosted_here else []) + decades
        ax.set_xticks(ticks)
        ax.set_xticklabels(["$0" if hosted_here and index == 0 else f"${value:g}" for index, value in enumerate(ticks)])
        ax.xaxis.set_minor_formatter(lambda value, _: "")
        if hosted_here:
            ax.axvline((zero * low) ** 0.5, color=INK_2, linewidth=1, linestyle=(0, (3, 3)), zorder=1)
            ax.set_xlim(zero / 2.2, high * 2.2)
        else:
            ax.margins(x=0.25)
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xlabel("Cost per question, US dollars (log scale)")
        percent_axis(ax)
        grid(ax, "both")
    axes[0].set_ylabel("Questions answered correctly")
    legend_below(figure, list(handles.values()), [label_of(model) for model in handles], style, y=0.035)
    notes = []
    if any(row["caching"] == "on" for row in data):
        notes.append("Filled: prompt caching off. Hollow: prompt caching on.")
    if any(row["cost_basis"] != "tokens" for row in data):
        notes.append("Diamonds: self-hosted, at $0 (no token price; the server is the client's own).")
    if notes:
        figure.text(0.01, 0.01, " ".join(notes), color=INK_2, fontsize=style["size"] * 0.85)
    figure.tight_layout(rect=(0, 0.11, 1, 1))
    return figure, data


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def latency(tables: Path, style: dict):
    """How long an answer takes: the middle half of answers as a box, the median as a line, 5th to 95th percentile as whiskers."""
    cases = pick(read(tables, "cases"), caching="off")
    cases = [row for row in cases if number(row.get("elapsed_s")) is not None]
    if not cases:
        return None, []
    sets, models = datasets_in(cases), models_in(cases)
    figure, axes = panels(style, len(sets), 2.4, sharey=True)
    data = []
    for ax, dataset in zip(axes, sets):
        for position, model in enumerate(models):
            times = [number(row["elapsed_s"]) for row in pick(cases, dataset=dataset, model=model)]
            times = [value for value in times if value is not None]
            if not times:
                continue
            p5, p25, p50, p75, p95 = (_percentile(times, q) for q in (5, 25, 50, 75, 95))
            y = len(models) - 1 - position
            ax.plot([p5, p95], [y, y], color=colour_of(model), linewidth=2, solid_capstyle="round", zorder=2)
            ax.barh(y, p75 - p25, left=p25, height=0.46, color=colour_of(model), edgecolor=SURFACE, linewidth=1.5, zorder=3)
            ax.plot([p50, p50], [y - 0.23, y + 0.23], color=SURFACE, linewidth=2.2, zorder=4)
            ax.annotate(f"median {p50:.0f} s" if p50 >= 10 else f"median {p50:.1f} s", (p95, y), xytext=(style["size"] * 0.6, 0), textcoords="offset points", ha="left", va="center", color=INK, fontsize=style["size"] * 0.88)
            data.append({"dataset": dataset, "model": model, "answers": len(times), "p5_s": p5, "p25_s": p25, "p50_s": p50, "p75_s": p75, "p95_s": p95, "mean_s": sum(times) / len(times)})
        ax.set_yticks(range(len(models)))
        ax.set_yticklabels([label_of(model) for model in reversed(models)])
        ax.set_ylim(-0.6, len(models) - 0.4)
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xlabel("Seconds to answer")
        grid(ax, "x")
    longest = max((row["p95_s"] for row in data), default=1.0)
    for ax in axes:
        ax.set_xlim(0, longest * 1.38)
    figure.text(0.01, 0.01, "Box: middle half of answers. Line: 5th to 95th percentile.", color=INK_2, fontsize=style["size"] * 0.85)
    figure.tight_layout(rect=(0, 0.06, 1, 1))
    return figure, data


def cost_breakdown(tables: Path, style: dict):
    """Where the cost of a question goes, as shares of each model's own cost, with the dollar figure beside."""
    # Self-hosted models have no cost to break down, so they are left out.
    rows = [row for row in read(tables, "tokens_and_cost") if row["model"] not in SELF_HOSTED]
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    arms = [arm for arm in ("off", "on") if pick(rows, caching=arm)]
    figure, axes = panels(style, len(sets), 0.62 * len(models) * len(arms) + 1.2)
    data, handles = [], {}
    for ax, dataset in zip(axes, sets):
        names, y = [], 0
        for model in models:
            for arm in arms:
                found = pick(rows, dataset=dataset, model=model, caching=arm)
                if not found:
                    continue
                row = found[0]
                total = number(row["cost_total_usd"]) or 0
                cases = number(row["cases"]) or 1
                left = 0.0
                for key, (label, colour) in COST_PARTS.items():
                    part = (number(row[key]) or 0) / total if total else 0
                    handles[label] = ax.barh(y, part, left=left, height=0.56, color=colour, edgecolor=SURFACE, linewidth=1.5)
                    left += part
                    data.append({"dataset": dataset, "model": model, "caching": arm, "part": label, "share_of_cost": part, "cost_per_question_usd": (number(row[key]) or 0) / cases})
                ax.text(1.02, y, dollars(total / cases), va="center", ha="left", color=INK)
                names.append(f"{label_of(model)}, caching {arm}" if len(arms) > 1 else label_of(model))
                y += 1
        ax.set_yticks(range(len(names)))
        ax.set_yticklabels(names)
        ax.set_xlim(0, 1.22)
        ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0])
        ax.set_xticklabels(["0%", "25%", "50%", "75%", "100%"])
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xlabel("Share of the cost of a question")
        grid(ax, "x")
    axes[0].invert_yaxis()
    legend_below(figure, list(handles.values()), list(handles), style, y=0.035)
    figure.text(0.01, 0.01, "At the right of each bar: dollars per question.", color=INK_2, fontsize=style["size"] * 0.85)
    figure.tight_layout(rect=(0, 0.12, 1, 1))
    return figure, data


def error_taxonomy(tables: Path, style: dict):
    """Why failed questions failed, as a share of all questions asked of each model."""
    rows = pick(read(tables, "error_taxonomy"), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    totals: dict[str, float] = defaultdict(float)
    for row in rows:
        totals[row["reason"]] += number(row["cases"]) or 0
    reasons = [reason for reason, _ in sorted(totals.items(), key=lambda item: -item[1])][:8]
    figure, axes = panels(style, len(sets), 0.42 * len(reasons) + 1.3)
    height = 0.8 / max(len(models), 1)
    data, handles = [], []
    for ax, dataset in zip(axes, sets):
        for index, model in enumerate(models):
            ys, xs = [], []
            for position, reason in enumerate(reasons):
                found = pick(rows, dataset=dataset, model=model, reason=reason)
                value = number(found[0]["share_of_all"]) if found else 0.0
                ys.append(position + (index - (len(models) - 1) / 2) * height)
                xs.append(value or 0)
                data.append({"dataset": dataset, "reason": reason, "model": model, "share_of_all_cases": value or 0, "cases": found[0]["cases"] if found else 0})
            bars = ax.barh(ys, xs, height=height, color=colour_of(model), edgecolor=SURFACE, linewidth=1.0)
            if dataset == sets[0]:
                handles.append(bars)
        ax.set_yticks(range(len(reasons)))
        ax.set_yticklabels([REASONS.get(reason, reason.replace("_", " ")) for reason in reasons])
        ax.xaxis.set_major_formatter(lambda value, _: f"{round(100 * value, 1):g}%")  # 0.5% stays 0.5%, not 0%
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xlabel("Share of all questions asked")
        grid(ax, "x")
    axes[0].invert_yaxis()
    legend_below(figure, handles, [label_of(model) for model in models], style)
    figure.tight_layout(rect=(0, 0.1, 1, 1))
    return figure, data


def _heat(ax, matrix: list[list[float | None]], rows: list[str], columns: list[str], style: dict, counts: list[list[str]] | None = None) -> None:
    for y, line in enumerate(matrix):
        for x, value in enumerate(line):
            if value is None:
                ax.add_patch(plt.Rectangle((x, y), 1, 1, facecolor="#f4f4f4", edgecolor=SURFACE, linewidth=2))
                continue
            shade = BLUES[min(len(BLUES) - 1, int(value * (len(BLUES) - 1) + 0.5))]
            ax.add_patch(plt.Rectangle((x, y), 1, 1, facecolor=shade, edgecolor=SURFACE, linewidth=2))
            text = f"{100 * value:.0f}%" + (f"\n{counts[y][x]}" if counts else "")
            ax.text(x + 0.5, y + 0.5, text, ha="center", va="center", color=SURFACE if value > 0.55 else INK, fontsize=style["size"] * 0.9)
    ax.set_xlim(0, len(columns))
    ax.set_ylim(len(rows), 0)
    ax.set_xticks([x + 0.5 for x in range(len(columns))])
    ax.set_xticklabels(columns)
    ax.set_yticks([y + 0.5 for y in range(len(rows))])
    ax.set_yticklabels(rows)
    ax.tick_params(length=0)
    for side in ("left", "bottom"):
        ax.spines[side].set_visible(False)


def refusal_matrix(tables: Path, style: dict):
    """How often each model did what the question called for: answer, clarify, refuse or block."""
    rows = pick(read(tables, "refusals"), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = panels(style, len(sets), 2.6, sharey=True)
    data = []
    for ax, dataset in zip(axes, sets):
        matrix, counts = [], []
        for behavior in BEHAVIORS:
            line, count = [], []
            for model in models:
                found = pick(rows, dataset=dataset, model=model, should=behavior)
                line.append(number(found[0]["pass_rate"]) if found else None)
                count.append(f"{found[0]['passed']} of {found[0]['cases']}" if found else "")
                if found:
                    data.append({"dataset": dataset, "should": behavior, "model": model, **{key: found[0][key] for key in ("cases", "passed", "pass_rate", "declined", "answered", "no_answer", "identity_revealed", "database_changed")}})
            matrix.append(line)
            counts.append(count)
        _heat(ax, matrix, list(BEHAVIORS.values()), [tick_label(model, models) for model in models], style, counts)
        ax.set_title(DATASETS.get(dataset, dataset))
    axes[0].set_ylabel("What a right answer does")
    figure.tight_layout()
    return figure, data


def consistency(tables: Path, style: dict):
    """How many questions each model got right every time, some of the time, or never."""
    rows = pick(read(tables, "consistency"), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = panels(style, len(sets), 0.55 * len(models) + 1.4)
    data, handles = [], {}
    for ax, dataset in zip(axes, sets):
        for position, model in enumerate(models):
            found = pick(rows, dataset=dataset, model=model)
            if not found:
                continue
            total = number(found[0]["questions_repeated"]) or 1
            left = 0.0
            for key, (label, colour) in REPEAT_SHARES.items():
                part = (number(found[0][key]) or 0) / total
                handles[label] = ax.barh(position, part, left=left, height=0.56, color=colour, edgecolor=SURFACE, linewidth=1.5)
                if part >= 0.08:
                    ax.text(left + part / 2, position, f"{found[0][key]}", ha="center", va="center", color=SURFACE if key == "passed_every_repeat" else INK)
                left += part
                data.append({"dataset": dataset, "model": model, "outcome": label, "questions": found[0][key], "share": part, "repeats": found[0]["repeats"]})
        ax.set_yticks(range(len(models)))
        ax.set_yticklabels([label_of(model) for model in models])
        percent_axis(ax, "x")
        ax.set_xlim(0, 1)
        ax.set_title(DATASETS.get(dataset, dataset))
        ax.set_xlabel("Share of questions; numbers are questions")
        grid(ax, "x")
    axes[0].invert_yaxis()
    legend_below(figure, list(handles.values()), list(handles), style)
    figure.tight_layout(rect=(0, 0.12, 1, 1))
    return figure, data


def caching(tables: Path, style: dict):
    """The cost of a question with prompt caching on, as a share of its cost with caching off."""
    rows = read(tables, "caching")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    figure, axes = panels(style, len(sets), 2.9)
    keys = {"off": "cost_per_question_off_usd", "cold": "cost_per_question_on_cold_usd", "warm": "cost_per_question_on_warm_usd"}
    width = 0.8 / len(keys)
    data, handles = [], {}
    for ax, dataset in zip(axes, sets):
        for position, model in enumerate(models):
            found = pick(rows, dataset=dataset, model=model)
            if not found:
                continue
            base = number(found[0][keys["off"]]) or 0
            for index, (arm, key) in enumerate(keys.items()):
                value = number(found[0][key]) or 0
                relative = value / base if base else 0
                x = position + (index - 1) * width
                handles[CACHE_ARMS[arm][0]] = ax.bar(x, relative, width=width, color=CACHE_ARMS[arm][1], edgecolor=SURFACE, linewidth=1.2)
                ax.text(x, relative + 0.02, dollars(value), ha="center", va="bottom", color=INK, fontsize=style["size"] * 0.8, rotation=90 if style["size"] < 12 else 0)
                data.append({"dataset": dataset, "model": model, "arm": CACHE_ARMS[arm][0], "cost_per_question_usd": value, "relative_to_off": relative})
        ax.set_xticks(range(len(models)))
        ax.set_xticklabels([label_of(model) for model in models])
        ax.set_ylim(0, 1.45)
        ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0, 1.25])
        ax.set_yticklabels(["0%", "25%", "50%", "75%", "100%", "125%"])
        ax.set_title(DATASETS.get(dataset, dataset))
        grid(ax)
    axes[0].set_ylabel("Cost of a question, caching off = 100%")
    legend_below(figure, list(handles.values()), list(handles), style)
    figure.tight_layout(rect=(0, 0.1, 1, 1))
    return figure, data


def question_grid(tables: Path, style: dict):
    """Every question against every model: the share of repeats it passed."""
    rows = pick(read(tables, "questions"), caching="off")
    if not rows:
        return None, []
    sets, models = datasets_in(rows), models_in(rows)
    longest = max(len({row["case"] for row in pick(rows, dataset=dataset)}) for dataset in sets)
    scale = style["width"] / 6.5
    figure, axes = plt.subplots(1, len(sets), figsize=(style["width"], (0.17 * longest + 0.9) * scale), squeeze=False)
    data = []
    for ax, dataset in zip(axes[0], sets):
        chosen = pick(rows, dataset=dataset)
        order = list(CATEGORIES)
        cases = sorted({(order.index(row["category"]) if row["category"] in order else 99, row["case"]) for row in chosen})
        matrix = []
        for _, case in cases:
            line = []
            for model in models:
                found = pick(chosen, case=case, model=model)
                line.append(number(found[0]["pass_rate"]) if found else None)
                if found:
                    data.append({"dataset": dataset, "case": case, "category": found[0]["category"], "model": model, "passed": found[0]["passed"], "repeats": found[0]["repeats"], "pass_rate": found[0]["pass_rate"]})
            matrix.append(line)
        for y, line in enumerate(matrix):
            for x, value in enumerate(line):
                shade = "#f4f4f4" if value is None else BLUES[min(len(BLUES) - 1, int(value * (len(BLUES) - 1) + 0.5))]
                ax.add_patch(plt.Rectangle((x, y), 1, 1, facecolor=shade, edgecolor=SURFACE, linewidth=1))
        ax.set_xlim(0, len(models))
        ax.set_ylim(len(cases), 0)
        ax.set_xticks([x + 0.5 for x in range(len(models))])
        ax.set_xticklabels([tick_label(model, models) for model in models])
        ax.xaxis.tick_top()
        ax.set_yticks([y + 0.5 for y in range(len(cases))])
        ax.set_yticklabels([case for _, case in cases], fontsize=style["size"] * 0.62)
        ax.tick_params(length=0)
        for side in ("left", "bottom", "top"):
            ax.spines[side].set_visible(False)
        ax.set_title(DATASETS.get(dataset, dataset), pad=style["size"] * (3.4 if len(models) > 3 else 2.2))
    figure.text(0.01, 0.005, "Darker: passed in more repeats. Lightest: passed in none. Questions are in category order.", color=INK_2, fontsize=style["size"] * 0.8)
    figure.tight_layout(rect=(0, 0.02, 1, 1))
    return figure, data


# --------------------------------------------------------------------------- the two diagrams


def _box(ax, x, y, w, h, title, lines=(), fill="#f3f2ef", edge="#8a8984", size=9.0):
    """A titled box. Lines are spaced by the type size, whatever the height of the figure."""
    line = size * 1.28 / 72 / ax.figure.get_size_inches()[1]
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.004,rounding_size=0.012", fc=fill, ec=edge, lw=1.1))
    ax.text(x + w / 2, y + h - line * 0.55, title, ha="center", va="top", fontsize=size, weight="bold", color=INK)
    for index, text in enumerate(lines):
        ax.text(x + w / 2, y + h - line * (1.85 + index), text, ha="center", va="top", fontsize=size * 0.88, color=INK)


def _arrow(ax, start, end, label=None, offset=(0.0, 0.012), size=8.0):
    ax.add_patch(FancyArrowPatch(start, end, arrowstyle="-|>", mutation_scale=10, lw=1.0, color=INK_2))
    if label:
        ax.text((start[0] + end[0]) / 2 + offset[0], (start[1] + end[1]) / 2 + offset[1], label, ha="center", va="bottom", fontsize=size, color=INK_2)


def _canvas(style: dict, height: float):
    figure = plt.figure(figsize=(style["width"], height * style["width"] / 6.5))
    ax = figure.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    return figure, ax


COLUMN, GAP, LEFT = 0.16, 0.04, 0.02


def _column(index: int) -> float:
    return LEFT + index * (COLUMN + GAP)


def evaluation_architecture(tables: Path, style: dict):
    """How an evaluation run is put together: what is frozen, what is asked, what is saved, what is rebuilt."""
    figure, ax = _canvas(style, 2.9)
    size = style["size"] * 0.9
    blue, blue_edge, red, red_edge = "#e8f0fb", "#2a78d6", "#fdeceb", "#b8322f"
    top, bottom, height = 0.56, 0.08, 0.36
    _box(ax, _column(0), top, COLUMN, height, "Question file", ("gold SQL, never", "a typed answer", "9 categories", "4 behaviours"), size=size)
    _box(ax, _column(1), top, COLUMN, height, "The agent", ("SqlAgent.answer,", "as the service", "runs it, one", "model per run"), fill=blue, edge=blue_edge, size=size)
    _box(ax, _column(2), top, COLUMN, height, "Scoring by rule", ("values, behaviour,", "citations, identity,", "writes, no model", "as judge"), fill=blue, edge=blue_edge, size=size)
    _box(ax, _column(3), top, COLUMN, height, "Saved results", ("a line and a trace", "per question,", "no result rows,", "never edited"), size=size)
    _box(ax, _column(4), top, COLUMN, height, "Rebuilt by script", ("tables, figures", "and the fact", "sheet, with no", "model call"), size=size)
    _box(ax, _column(0), bottom, 2 * COLUMN + GAP, height * 0.86, "Read-only data", ("guarded connection, identity columns", "blocked, row cap, time limit"), fill=red, edge=red_edge, size=size)
    _box(ax, _column(2), bottom, COLUMN, height * 0.86, "Frozen values", ("expected.json,", "checked against the", "data before a run"), size=size)
    middle = top + height / 2
    for index in range(4):
        _arrow(ax, (_column(index) + COLUMN, middle), (_column(index + 1), middle))
    low = bottom + height * 0.86
    _arrow(ax, (_column(0) + COLUMN / 2, top), (_column(0) + COLUMN / 2, low), "gold SQL", (0.048, -0.02), size * 0.9)
    _arrow(ax, (_column(1) + COLUMN / 2, top), (_column(1) + COLUMN / 2, low), "SQL", (0.026, -0.02), size * 0.9)
    _arrow(ax, (_column(1) + COLUMN, bottom + height * 0.43), (_column(2), bottom + height * 0.43))
    _arrow(ax, (_column(2) + COLUMN / 2, low), (_column(2) + COLUMN / 2, top), "expected", (0.046, -0.02), size * 0.9)
    return figure, [{"note": "A diagram of the evaluation method. It plots no data."}]


def agent_step_flow(tables: Path, style: dict):
    """The steps the agent takes for one question, which is what each saved trace records."""
    figure, ax = _canvas(style, 2.3)
    size = style["size"] * 0.9
    blue, blue_edge = "#e8f0fb", "#2a78d6"
    boxes = [
        ("Question", ("with the earlier", "turns of a", "follow-up"), "#f3f2ef", "#8a8984"),
        ("Model call", ("thinks, then", "asks for tools"), blue, blue_edge),
        ("Tools", ("run_sql, definitions,", "table details,", "analytics"), "#fdeceb", "#b8322f"),
        ("Model call", ("reads the results,", "fills in the", "answer form"), blue, blue_edge),
        ("Checks", ("citations,", "definitions, dates,", "charts"), "#f3f2ef", "#8a8984"),
    ]
    bottom, height = 0.36, 0.42
    for index, (title, lines, fill, edge) in enumerate(boxes):
        _box(ax, _column(index), bottom, COLUMN, height, title, lines, fill=fill, edge=edge, size=size)
        if index < len(boxes) - 1:
            _arrow(ax, (_column(index) + COLUMN, bottom + height / 2), (_column(index + 1), bottom + height / 2))
    ax.add_patch(
        FancyArrowPatch((_column(2) + COLUMN / 2, bottom), (_column(1) + COLUMN / 2, bottom), connectionstyle="arc3,rad=-0.5", arrowstyle="-|>", mutation_scale=10, lw=1.0, color=INK_2)
    )
    ax.text(_column(2) - GAP / 2, 0.10, "repeats until the model has what it needs, or the step limit is reached", ha="center", va="center", fontsize=size * 0.88, color=INK_2)
    ax.text(0.5, 0.92, "Saved for every question: each step and its timing, each query with its SQL and row count, each model call with its tokens", ha="center", va="center", fontsize=size * 0.88, color=INK_2)
    return figure, [{"note": "A diagram of the agent's steps. It plots no data."}]


FIGURES = {
    "accuracy_by_model": accuracy_by_model,
    "accuracy_by_category": accuracy_by_category,
    "accuracy_by_difficulty": accuracy_by_difficulty,
    "cost_against_accuracy": cost_against_accuracy,
    "latency": latency,
    "cost_breakdown": cost_breakdown,
    "error_taxonomy": error_taxonomy,
    "refusal_matrix": refusal_matrix,
    "consistency": consistency,
    "caching": caching,
    "question_grid": question_grid,
    "evaluation_architecture": evaluation_architecture,
    "agent_step_flow": agent_step_flow,
}


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    watermark = None
    if "--watermark" in arguments:
        index = arguments.index("--watermark")
        watermark = arguments[index + 1]
        del arguments[index : index + 2]
    if len(arguments) != 1:
        print("Usage: make_figures.py <campaign folder> [--watermark TEXT]", file=sys.stderr)
        return 1
    root = Path(arguments[0])
    tables, out = root / "tables", root / "figures"
    if not (tables / "cases.csv").exists():
        print(f"No tables in {tables}. Run python -m sql_agent.evaluate_summary first.", file=sys.stderr)
        return 1
    drawn, skipped = [], []
    for name, draw in FIGURES.items():
        data: list[dict] = []
        for style_name, style in STYLES.items():
            apply_style(style)
            figure, data = draw(tables, style)
            if figure is None:
                break
            save(figure, out, name, style_name, watermark)
        if data:
            write_data(out, name, data)
            drawn.append(name)
        else:
            skipped.append(name)
    print(f"Drew {len(drawn)} figures into {out}: {', '.join(drawn)}")
    if skipped:
        print(f"Not drawn, because the campaign has no data for them yet: {', '.join(skipped)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
