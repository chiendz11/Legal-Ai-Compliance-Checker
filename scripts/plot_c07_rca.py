"""Plot the one-primary-per-mismatch attribution for the frozen DEV cohorts."""

import argparse
from itertools import accumulate
from pathlib import Path

from matplotlib import pyplot as plt
from matplotlib.ticker import PercentFormatter

from scripts.c07_rca_inputs import ARMS
from scripts.run_benchmark import read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = read_json(args.summary)
    plt.switch_backend("Agg")
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8), layout="constrained")
    palette = {"CONFIRMED": "#245b88", "PROBABLE": "#80b3cc", "UNRESOLVED": "#a4a7ad"}
    for arm, ax in zip(ARMS, axes, strict=True):
        counts = data[arm]["primary_by_confidence"]
        names = sorted(counts, key=lambda k: (-sum(counts[k].values()), k))
        stack = [0] * len(names)
        for confidence, color in palette.items():
            values = [counts[k].get(confidence, 0) for k in names]
            ax.bar(names, values, bottom=stack, label=confidence, color=color)
            stack = [a + b for a, b in zip(stack, values, strict=True)]
        ax.bar_label(ax.containers[-1], labels=[str(v) for v in stack], padding=3)
        ax.set_ylim(0, max(stack) * 1.20)
        ax.set_title(f"{arm}  |  {data[arm]['mismatched']} mismatches", loc="left")
        ax.set_ylabel("Criteria")
        ax.set_axisbelow(True)
        ax.grid(axis="y", alpha=0.2)
        right = ax.twinx()
        right.plot(
            names,
            [n / sum(stack) for n in accumulate(stack)],
            color="#b05829",
            marker="o",
            linewidth=1.5,
        )
        right.set_ylim(0, 1.06)
        right.yaxis.set_major_formatter(PercentFormatter(1))
        right.set_ylabel("Cumulative share")
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="outside lower center",
        ncols=3,
        frameon=False,
    )
    fig.savefig(args.output, dpi=180)


if __name__ == "__main__":
    main()
