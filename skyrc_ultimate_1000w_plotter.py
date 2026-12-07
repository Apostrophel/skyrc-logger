"""
Plot and check the CSV log written by skyrc_ultimate_1000w_logger.py, as a battery health test.

Two ways to use the script:
    (1) Finished log:  python skyrc_ultimate_1000w_plotter.py [charge_log.csv] [--save plot.png]
    (2) Live test:     python skyrc_ultimate_1000w_plotter.py [charge_log.csv] --live
        Re-reads the CSV every few seconds while the logger is running and redraws the plots.

The charger reports its own counted charge ('charge_total', Ah). This script also integrates the
measured current over time and compares the two: a large difference means either the current
measurement or the charger's counting is off, so the capacity number should not be trusted.

The logger appends every run to the same CSV. Runs are split wherever there is a gap of more
than SESSION_GAP_SECONDS between rows. The newest run is plotted unless --session is given;
--list-sessions shows them all.

Health numbers printed and shown in the plot titles:
    - capacity (Ah) charged/discharged, by the charger and by integrating the current
    - energy (Wh), integrated volt_total * current
    - internal resistance estimate (mOhm), from the voltage jump when the current starts
    - cell imbalance (mV), largest spread between cells
    - temperature rise
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation

### Configuration
DEFAULT_LOG_FILE = Path("charge_log.csv")
SESSION_GAP_SECONDS = 10  # a gap longer than this between rows starts a new run
LIVE_REFRESH_SECONDS = 2
CHARGE_MISMATCH_WARN_PERCENT = 5  # warn if charger count and integrated current differ by more

# Line colors: cells take the categorical slots in fixed order, the rest are single series.
CATEGORICAL = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']
SINGLE_SERIES = '#257de0'
TEXT_PRIMARY = '#191919'
TEXT_SECONDARY = '#666666'
GRID = '#e5e5e5'
ACTIVE_SHADE = '#efefef'


### Loading and splitting the log

def load_log(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    return df.sort_values('timestamp').reset_index(drop=True)


def split_sessions(df: pd.DataFrame) -> list[pd.DataFrame]:
    gap = df['timestamp'].diff().dt.total_seconds() > SESSION_GAP_SECONDS
    session_ids = gap.cumsum()
    return [session.reset_index(drop=True) for _, session in df.groupby(session_ids)]


def cell_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c.startswith('volt_') and c[5:].isdigit()]


def list_sessions(sessions: list[pd.DataFrame]):
    for i, s in enumerate(sessions):
        statuses = ', '.join(f"{name} {count}" for name, count in s['status'].value_counts().items())
        print(f"[{i}] {s['timestamp'].iloc[0]}  {len(s)} rows  ({statuses})")


### Derived values

def add_derived_columns(session: pd.DataFrame) -> pd.DataFrame:
    # Adds elapsed time, integrated charge and energy, and both charge counts aligned to zero
    # at the first ACTIVE row (the charger's charge_total can hold an old value before that).
    s = session.copy()
    seconds = (s['timestamp'] - s['timestamp'].iloc[0]).dt.total_seconds().to_numpy()
    s['elapsed_min'] = seconds / 60

    current = s['current'].to_numpy()
    power = current * s['volt_total'].to_numpy()
    dt = np.diff(seconds)
    s['integrated_ah'] = np.concatenate([[0], np.cumsum((current[1:] + current[:-1]) / 2 * dt)]) / 3600
    s['integrated_wh'] = np.concatenate([[0], np.cumsum((power[1:] + power[:-1]) / 2 * dt)]) / 3600

    s['charger_ah_aligned'] = np.nan
    s['integrated_ah_aligned'] = np.nan
    active_rows = s.index[s['status'] == 'ACTIVE']
    if len(active_rows):
        start = active_rows[0]
        s.loc[start:, 'charger_ah_aligned'] = s.loc[start:, 'charge_total'] - s.at[start, 'charge_total']
        s.loc[start:, 'integrated_ah_aligned'] = s.loc[start:, 'integrated_ah'] - s.at[start, 'integrated_ah']

    cells = cell_columns(s)
    s['cell_spread_mv'] = (s[cells].max(axis=1) - s[cells].min(axis=1)) * 1000
    return s


def estimate_internal_resistance(s: pd.DataFrame) -> dict | None:
    # Rough estimate: R = |V_loaded - V_rest| / I, from the last resting row before the current
    # starts and the first row where the current has reached 90% of its typical active value.
    # Needs some resting rows before activation; ramps and surface charge make it approximate.
    active = s[s['status'] == 'ACTIVE']
    if active.empty or active['current'].median() <= 0:
        return None
    start = active.index[0]
    resting = s.loc[:start - 1]
    resting = resting[resting['current'] == 0]
    loaded = active[active['current'] >= 0.9 * active['current'].median()]
    if resting.empty or loaded.empty:
        return None
    rest, load = resting.iloc[-1], loaded.iloc[0]
    current = load['current']
    cells = cell_columns(s)
    return {
        'current': current,
        'pack_mohm': abs(load['volt_total'] - rest['volt_total']) / current * 1000,
        'cells_mohm': {c: abs(load[c] - rest[c]) / current * 1000 for c in cells},
    }


def summarize(s: pd.DataFrame) -> dict:
    active = s[s['status'] == 'ACTIVE']
    summary = {
        'start': s['timestamp'].iloc[0],
        'duration_min': s['elapsed_min'].iloc[-1],
        'active_min': len(active) and (active['elapsed_min'].iloc[-1] - active['elapsed_min'].iloc[0]),
        'final_status': s['status'].iloc[-1],
        'charger_ah': s['charger_ah_aligned'].max(),
        'integrated_ah': s['integrated_ah_aligned'].max(),
        'energy_wh': s['integrated_wh'].iloc[-1],
        'max_spread_mv': s['cell_spread_mv'].max(),
        'final_spread_mv': s['cell_spread_mv'].iloc[-1],
        'temp_rise': s['system_temp'].max() - s['system_temp'].iloc[0],
        'resistance': estimate_internal_resistance(s),
    }
    summary['mismatch_percent'] = charge_mismatch_percent(summary['charger_ah'], summary['integrated_ah'])
    return summary


def charge_mismatch_percent(charger_ah: float, integrated_ah: float) -> float:
    if not charger_ah or np.isnan(charger_ah) or np.isnan(integrated_ah):
        return np.nan
    return (integrated_ah - charger_ah) / charger_ah * 100


def print_summary(summary: dict):
    print(f"Run started {summary['start']}, {summary['duration_min']:.1f} min logged, "
          f"{summary['active_min']:.1f} min active, final status {summary['final_status']}")
    if np.isnan(summary['charger_ah']):
        print("  Charge:                    no ACTIVE period in this run")
    else:
        print_charge_summary(summary)
    print(f"  Energy:                    {summary['energy_wh']:8.2f} Wh")
    print(f"  Cell spread max / final:   {summary['max_spread_mv']:5.0f} / {summary['final_spread_mv']:.0f} mV")
    print(f"  Temperature rise:          {summary['temp_rise']:8.0f} C")
    print_resistance_summary(summary['resistance'])


def print_charge_summary(summary: dict):
    print(f"  Charge (charger count):    {summary['charger_ah'] * 1000:8.0f} mAh")
    print(f"  Charge (integrated I):     {summary['integrated_ah'] * 1000:8.0f} mAh")
    print(f"  Integrated vs charger:     {summary['mismatch_percent']:+8.1f} %")
    if abs(summary['mismatch_percent']) > CHARGE_MISMATCH_WARN_PERCENT:
        print(f"  WARNING: charger count and integrated current differ by more than "
              f"{CHARGE_MISMATCH_WARN_PERCENT} %")


def print_resistance_summary(resistance: dict | None):
    if resistance is None:
        print("  Internal resistance:       not available (needs resting rows before the current starts)")
        return
    cells = '  '.join(f"{c}: {r:.1f}" for c, r in resistance['cells_mohm'].items())
    print(f"  Internal resistance (est): {resistance['pack_mohm']:8.1f} mOhm pack at "
          f"{resistance['current']:.2f} A;  cells mOhm: {cells}")


### Plotting

def create_figure():
    fig, axes = plt.subplots(5, 1, sharex=True, figsize=(11, 12),
                             gridspec_kw={'height_ratios': [2, 2, 1.4, 1.4, 1]})
    fig.subplots_adjust(left=0.08, right=0.84, top=0.93, bottom=0.05, hspace=0.45)
    return fig, axes


def style_axis(ax, title: str, ylabel: str):
    ax.set_title(title, loc='left', fontsize=10, color=TEXT_PRIMARY)
    ax.set_ylabel(ylabel, color=TEXT_SECONDARY, fontsize=9)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=8, length=0)
    ax.ticklabel_format(axis='y', useOffset=False, style='plain')
    ax.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ('top', 'right', 'left'):
        ax.spines[side].set_visible(False)
    ax.spines['bottom'].set_color(GRID)


def shade_active_period(ax, s: pd.DataFrame):
    active = s[s['status'] == 'ACTIVE']
    if not active.empty:
        ax.axvspan(active['elapsed_min'].iloc[0], active['elapsed_min'].iloc[-1],
                   color=ACTIVE_SHADE, zorder=0, label='ACTIVE')


def plot_line(ax, x, y, color, label=None, linestyle='-'):
    ax.plot(x, y, color=color, linewidth=1.5, linestyle=linestyle, label=label)


def add_legend(ax):
    ax.legend(loc='upper left', bbox_to_anchor=(1.01, 1), frameon=False, fontsize=8,
              labelcolor=TEXT_PRIMARY)


def draw_session(fig, axes, s: pd.DataFrame, summary: dict, live: bool = False):
    for ax in axes:
        ax.clear()
        shade_active_period(ax, s)
    x = s['elapsed_min']
    ax_volt, ax_cells, ax_current, ax_charge, ax_temp = axes

    plot_line(ax_volt, x, s['volt_total'], SINGLE_SERIES)
    style_axis(ax_volt, f"Pack voltage   (now {s['volt_total'].iloc[-1]:.3f} V)", 'V')

    for color, column in zip(CATEGORICAL, cell_columns(s)):
        plot_line(ax_cells, x, s[column], color, label=f"cell {int(column[5:]) + 1}")
    style_axis(ax_cells, f"Cell voltages   (spread max {summary['max_spread_mv']:.0f} mV, "
                         f"now {summary['final_spread_mv']:.0f} mV)", 'V')
    add_legend(ax_cells)

    plot_line(ax_current, x, s['current'], SINGLE_SERIES)
    resistance = summary['resistance']
    resistance_text = (f"est. internal resistance {resistance['pack_mohm']:.0f} mOhm"
                       if resistance else "internal resistance n/a")
    style_axis(ax_current, f"Current   ({resistance_text})", 'A')

    plot_line(ax_charge, x, s['charger_ah_aligned'] * 1000, CATEGORICAL[0], label='charger count')
    plot_line(ax_charge, x, s['integrated_ah_aligned'] * 1000, CATEGORICAL[1],
              label='integrated current', linestyle='--')
    style_axis(ax_charge, f"Charge since activation   ({charge_title_details(summary)})", 'mAh')
    add_legend(ax_charge)

    plot_line(ax_temp, x, s['system_temp'], SINGLE_SERIES)
    style_axis(ax_temp, f"Charger temperature   (rise {summary['temp_rise']:.0f} C)", 'C')
    ax_temp.set_xlabel('minutes since log start', color=TEXT_SECONDARY, fontsize=9)

    mode = 'LIVE  ' if live else ''
    fig.suptitle(f"{mode}SkyRC Ultimate 1000W log  -  {summary['start']:%Y-%m-%d %H:%M:%S}   "
                 f"status {summary['final_status']}", x=0.08, ha='left', fontsize=12,
                 color=TEXT_PRIMARY)


def charge_title_details(summary: dict) -> str:
    if np.isnan(summary['charger_ah']):
        return "no ACTIVE period yet"
    mismatch = summary['mismatch_percent']
    warn = '  CHECK' if abs(mismatch) > CHARGE_MISMATCH_WARN_PERCENT else ''
    return (f"charger {summary['charger_ah'] * 1000:.0f} mAh, "
            f"integrated {summary['integrated_ah'] * 1000:.0f} mAh, "
            f"integrated vs charger {mismatch:+.1f} %{warn};  {summary['energy_wh']:.2f} Wh")


def plot_finished_log(session: pd.DataFrame, save_path: Path | None):
    s = add_derived_columns(session)
    summary = summarize(s)
    print_summary(summary)
    fig, axes = create_figure()
    draw_session(fig, axes, s, summary)
    if save_path:
        fig.savefig(save_path, dpi=150)
        print(f"saved plot to {save_path.resolve()}")
    else:
        plt.show()


def run_live_plot(log_path: Path):
    # Re-read the whole CSV on every refresh and plot the newest run. At one row per second the
    # file stays small enough that this is simpler and safer than tailing it.
    fig, axes = create_figure()
    last_row_count = 0

    def refresh(_frame):
        nonlocal last_row_count
        try:
            df = load_log(log_path).dropna(subset=['timestamp', 'current'])
        except (OSError, ValueError, pd.errors.ParserError) as error:
            # The logger may be halfway through writing a row; try again on the next refresh.
            print(f"could not read {log_path}: {error}")
            return
        if df.empty or len(df) == last_row_count:
            return
        last_row_count = len(df)
        s = add_derived_columns(split_sessions(df)[-1])
        draw_session(fig, axes, s, summarize(s), live=True)

    # Keep a reference to the animation, or it gets garbage collected and stops updating.
    fig._live_animation = FuncAnimation(fig, refresh, interval=LIVE_REFRESH_SECONDS * 1000,
                                        cache_frame_data=False)
    plt.show()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('log_file', nargs='?', type=Path, default=DEFAULT_LOG_FILE)
    parser.add_argument('--live', action='store_true', help='follow the log while the logger runs')
    parser.add_argument('--session', type=int, default=-1, help='run index to plot (default: newest)')
    parser.add_argument('--list-sessions', action='store_true', help='list the runs in the log and quit')
    parser.add_argument('--save', type=Path, help='save the plot to this file instead of showing it')
    args = parser.parse_args()

    if args.live:
        run_live_plot(args.log_file)
    else:
        sessions = split_sessions(load_log(args.log_file))
        if args.list_sessions:
            list_sessions(sessions)
        else:
            plot_finished_log(sessions[args.session], args.save)
