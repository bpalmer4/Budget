"""Latest MYEFO: what moved the underlying cash balance since the Budget.

One stacked bar per fiscal year, from MYEFO's own reconciliation table. Each
segment is its effect on the underlying cash balance, so the segments sum to
the MYEFO − Budget revision in `chart_myefo_revisions.py`:

- Earlier stages (Budget → PEFO in election years), policy and parameters combined.
- Receipts: policy decisions / parameter and other variations.
- Payments: policy decisions / parameter and other variations — negated,
  since more spending lowers the balance.

A second chart groups the same table by component alone: policy decisions vs
parameter and other variations, each net of receipts and payments, with every
stage (e.g. Budget → PEFO) folded into its component.

A third chart moves to the headline cash balance: its MYEFO − Budget revision
split into the UCB revision and the revision to net cash flows from
investments in financial assets for policy purposes (IFAPPs — loans and
equity, e.g. Housing Australia, CEFC, student loans), the gap between the
two balances. It reads the aggregates parquets, not the reconciliation table.

As a check, each of the first two charts' totals is compared with MYEFO − Budget from the
aggregates parquets; the result is printed.

Run:
    uv run python -m src.charts.chart_myefo_drivers
"""

import mgplot as mg
import pandas as pd
from matplotlib.axes import Axes

from src.utilities.paths import PARQUET_DIR, ROOT

_UCB = "Underlying cash balance"
_HCB = "Headline cash balance"
_IFAPP = "Investments in financial assets for policy purposes"
_CHECK_TOLERANCE_B = 0.1  # table is in $m; aggregates are rounded to $0.1b
_FINAL_STAGE_SUFFIX = "MYEFO"
_SIGN = {"Receipts": 1.0, "Payments": -1.0, _UCB: 1.0}
_NET_EDGE = "black"
_NET_DOT_SIZE = 60  # points², matplotlib scatter size
_SHORT = {"Policy decisions": "policy decisions", "Parameter and other variations": "parameter variations"}
_LABEL_DECIMALS = 1
_LABEL_PAD_FRACTION = 0.12  # y-axis headroom beyond the bars, so value labels clear the tick labels
# Decisions chart: component → legend label, in bar order.
_COMPONENT_LABELS = {
    "Parameter and other variations": "Parameter and other variations (not decisions)",
    "Policy decisions": "Policy decisions",
}


def _components(recon: pd.DataFrame) -> pd.DataFrame:
    """Effect on the balance ($b) by component, all stages summed: rows are fiscal years."""
    df = recon.assign(effect=recon["value"] * recon["line_item"].map(_SIGN))
    unknown = set(df["component"]) - set(_COMPONENT_LABELS)
    if unknown:
        raise ValueError(f"Unexpected reconciliation components: {sorted(unknown)}")
    out = df.pivot_table(index="fiscal_year", columns="component", values="effect", aggfunc="sum")
    return out.loc[:, list(_COMPONENT_LABELS)].rename(columns=_COMPONENT_LABELS)


def _segments(recon: pd.DataFrame) -> pd.DataFrame:
    """Effect on the balance ($b): rows are fiscal years, columns are segments."""
    df = recon.assign(effect=recon["value"] * recon["line_item"].map(_SIGN))
    final = df["stage"].str.endswith(_FINAL_STAGE_SUFFIX)

    earlier = df[~final]
    parts: list[pd.Series] = []
    for stage, group in earlier.groupby("stage", sort=False):
        parts.append(group.groupby("fiscal_year")["effect"].sum().rename(str(stage)))
    for (line_item, component), group in df[final].groupby(["line_item", "component"], sort=False):
        label = f"{line_item}: {_SHORT.get(str(component), str(component))}"
        parts.append(group.groupby("fiscal_year")["effect"].sum().rename(label))
    out = pd.concat(parts, axis=1)
    # Earlier stages first, then Receipts before Payments.
    split = sorted((c for c in out.columns if ":" in c), key=lambda c: (not c.startswith("Receipts"), c))
    order = [c for c in out.columns if ":" not in c] + split
    return out.loc[:, order]


def _series(name: str, budget_year: str, line_item: str) -> pd.Series:
    """One line item ($b) from an estimates parquet, indexed by fiscal year."""
    df = pd.read_parquet(PARQUET_DIR / name)
    sel = df[(df["budget_year"] == budget_year) & (df["line_item"] == line_item) & (df["measure"] == "$b")]
    return sel.set_index("fiscal_year")["value"]


def _headline(budget_year: str) -> pd.DataFrame:
    """Headline cash balance revision (MYEFO − Budget, $b) split into its UCB and IFAPP parts.

    Headline = UCB + net IFAPP cash flows, so the IFAPP part is the headline
    revision less the UCB revision. Rows are the MYEFO's fiscal years.
    """
    myefo_ucb = _series("myefo_estimates.parquet", budget_year, _UCB)
    years = myefo_ucb.index
    ucb = myefo_ucb - _series("bp1_estimates.parquet", budget_year, _UCB).reindex(years)
    hcb = _series("myefo_estimates.parquet", budget_year, _HCB).reindex(years) - _series(
        "bp1_hcb.parquet", budget_year, _HCB
    ).reindex(years)
    out = pd.DataFrame({_UCB: ucb, _IFAPP: hcb - ucb})
    if out.isna().any().any():
        raise ValueError(f"{budget_year}: missing Budget or MYEFO cash balance values\n{out}")
    return out


def _check(segments: pd.DataFrame, budget_year: str) -> None:
    revision = (
        _series("myefo_estimates.parquet", budget_year, _UCB) - _series("bp1_estimates.parquet", budget_year, _UCB)
    ).dropna()
    for fy, total in segments.sum(axis=1).items():
        if not isinstance(fy, str):
            raise TypeError(f"Fiscal year index should be str, got {fy!r}")
        gap = total - revision[fy]
        status = "ok" if abs(gap) <= _CHECK_TOLERANCE_B else "MISMATCH"
        print(f"  {fy}: segments {total:+.2f} vs UCB revision {revision[fy]:+.1f} $b  {status}")


def _net_marker(ax: Axes, totals: pd.Series, lefts: list[float], rights: list[float]) -> None:
    """Net effect marker: raw matplotlib (agreed) — mgplot can't draw a per-bar tick."""
    centres = [(lo + hi) / 2 for lo, hi in zip(lefts, rights, strict=True)]
    ax.hlines(totals.to_numpy(), lefts, rights, color=_NET_EDGE, lw=2, zorder=4)
    ax.scatter(
        centres, totals.to_numpy(), s=_NET_DOT_SIZE, color="white", edgecolor=_NET_EDGE, zorder=5, label="Net effect"
    )


def _source_table(recon: pd.DataFrame, budget_year: str) -> str:
    tables = recon["source_table"].unique()
    if len(tables) != 1:
        raise ValueError(f"{budget_year}: expected one source table, got {list(tables)}")
    return str(tables[0])


def _finalise(
    ax: Axes,
    *,
    title: str,
    lheader: str,
    totals: pd.Series,
    source: str,
    ylim: tuple[float, float] | None = None,
) -> None:
    mg.finalise_plot(
        ax,
        title=title,
        ylim=ylim,
        filename=f"Australian Government {title}",
        ylabel="Effect on the balance ($ billion)",
        xlabel=None,
        y0=True,
        lheader=lheader,
        rheader="Net: " + ", ".join(f"{fy} {v:+.1f}" for fy, v in totals.items()),
        lfooter="Australia. General government sector. Cash. Changes since the Budget.",
        rfooter=f"Source: {source}",
        legend=True,
        show=False,
    )


def _plot_drivers(segments: pd.DataFrame, budget_year: str, table: str) -> None:
    """Plot one stacked segment per line item × component."""
    ax = mg.bar_plot(segments, stacked=True)
    bars = ax.containers[0]  # one bar per fiscal year
    centres = [b.get_x() + b.get_width() / 2 for b in bars]
    half = bars[0].get_width() / 4  # line spans the middle half of the bar
    totals = segments.sum(axis=1)
    _net_marker(ax, totals, [c - half for c in centres], [c + half for c in centres])
    title = f"{budget_year} MYEFO: what moved the underlying cash balance"
    _finalise(
        ax,
        title=title,
        lheader="Up: improves the balance. Higher payments show as down.",
        totals=totals,
        source=f"Treasury {budget_year} MYEFO {table}",
    )


def _plot_decisions(components: pd.DataFrame, budget_year: str, table: str) -> None:
    """Plot policy decisions vs parameter and other variations as grouped bars, net of receipts and payments."""
    ax = mg.bar_plot(components, annotate=True, above=True, rounding=_LABEL_DECIMALS)
    first, last = ax.containers[0], ax.containers[-1]  # leftmost and rightmost bar of each group
    lefts = [b.get_x() for b in first]
    rights = [b.get_x() + b.get_width() for b in last]
    totals = components.sum(axis=1)
    _net_marker(ax, totals, lefts, rights)
    low = min(float(components.min().min()), float(totals.min()), 0.0)
    high = max(float(components.max().max()), float(totals.max()), 0.0)
    pad = (high - low) * _LABEL_PAD_FRACTION
    title = f"{budget_year} MYEFO: decisions and windfalls in the cash balance"
    _finalise(
        ax,
        title=title,
        lheader="Up: improves the balance.",
        totals=totals,
        source=f"Treasury {budget_year} MYEFO {table}",
        ylim=(low - pad, high + pad),
    )


def _plot_headline(parts: pd.DataFrame, budget_year: str) -> None:
    """Plot the headline revision as stacked UCB and IFAPP parts, with the net marker."""
    ax = mg.bar_plot(parts, stacked=True)
    bars = ax.containers[0]  # one bar per fiscal year
    centres = [b.get_x() + b.get_width() / 2 for b in bars]
    half = bars[0].get_width() / 4  # line spans the middle half of the bar
    totals = parts.sum(axis=1)
    _net_marker(ax, totals, [c - half for c in centres], [c + half for c in centres])
    title = f"{budget_year} MYEFO: what moved the headline cash balance"
    _finalise(
        ax,
        title=title,
        lheader="Up: improves the balance. More policy loans and equity show as down.",
        totals=totals,
        source=f"Treasury {budget_year} BP1 + MYEFO cash flow statements",
    )


def main() -> None:
    """Draw the drivers (stacked) and decisions (grouped) charts for the latest MYEFO."""
    recon = pd.read_parquet(PARQUET_DIR / "myefo_reconciliation.parquet")
    budget_year = max(recon["budget_year"])
    latest = recon[recon["budget_year"] == budget_year]
    table = _source_table(latest, budget_year)
    mg.set_chart_dir(str(ROOT / "charts"))

    segments = _segments(latest)
    print(f"Latest MYEFO: {budget_year} ({table})\n{segments.round(2).to_string()}")
    _check(segments, budget_year)
    _plot_drivers(segments, budget_year, table)

    components = _components(latest)
    print(f"\n{components.round(2).to_string()}")
    _check(components, budget_year)
    _plot_decisions(components, budget_year, table)

    parts = _headline(budget_year)
    print(f"\nHeadline revision ($b, MYEFO − Budget):\n{parts.assign(Net=parts.sum(axis=1)).round(1).to_string()}")
    _plot_headline(parts, budget_year)


if __name__ == "__main__":
    main()
