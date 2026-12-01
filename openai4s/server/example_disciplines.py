"""G-29: example sessions from fields other than biology.

The bundled example was one biology analysis (the NIF3/DUF34 family). These
five sessions cover chemistry, clinical research, physics, the social
sciences and engineering. Each is seeded the way that example is -- its
prompt as the user's message, then real cells run in the session's own
kernel through the notebook REPL (``origin="example"``), then a closing
message reconciled against what actually ran -- with three differences:

* no model is called and nothing leaves the machine: the data are a
  published table typed into the cell, a fixed model, or a fixed random
  seed, so a run is deterministic;
* the figure needs matplotlib. Without it the plotting cell says so and the
  session still carries the computed table (a CSV artifact and the printed
  values): a text-only fallback rather than a failed example;
* the session's kernel is shut down afterwards, so five examples do not
  leave five idle workers behind.

Seeding is on demand (``POST /example/disciplines`` with ``confirm``), on a
background thread, at most once per example: the frame each one became is
recorded in the settings store and a seeded example is not run again while
that session exists.
"""

from __future__ import annotations

import json
import threading
import traceback
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from openai4s.observability import carry_context
from openai4s.server import example_session
from openai4s.server.urls import completion_artifact_url

EXAMPLE_PROJECT = "proj_example"
SETTING_KEY = "example_disciplines"


@dataclass(frozen=True)
class DisciplineExample:
    """One example session: who it is for, what it asks, the cells it runs."""

    key: str
    #: The research field it suits (`openai4s/onboarding_profile.py` FIELDS).
    field: str
    #: The kinds of data it shows (`onboarding_profile.DATA`).
    data: tuple[str, ...]
    name: Mapping[str, str]
    prompt: Mapping[str, str]
    closing: Mapping[str, str]
    cells: tuple[str, ...]
    figure: str
    table: str


# --- the cells ----------------------------------------------------------------
#
# Each example is two cells: the computation (stdlib only, prints the values
# and writes a CSV), then the figure (matplotlib, guarded). They are shown in
# the session's Notebook exactly as they ran.

_PLOT_GUARD = r"""
try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
except ImportError:
    plt = None
    print('matplotlib is not installed in this Python, so there is no figure; '
          'the values above and the CSV file are the result.')
"""

_TITRATION_COMPUTE = r"""
# Titration of 25.00 mL of 0.1000 M acetic acid with 0.1000 M NaOH.
# The pH at each volume solves the charge balance
#   [H+] + [Na+] = [OH-] + [A-],  [A-] = C_acid * Ka / (Ka + [H+])
# by bisection on log10[H+], with the dilution of both species.
import csv, math

KA, KW = 1.8e-5, 1.0e-14
C_ACID, V_ACID, C_BASE = 0.1000, 25.00, 0.1000

def ph_at(v_base):
    total = V_ACID + v_base
    acid = C_ACID * V_ACID / total
    sodium = C_BASE * v_base / total
    def excess(log_h):
        h = 10 ** log_h
        return h + sodium - KW / h - acid * KA / (KA + h)
    lo, hi = -14.0, 0.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if excess(mid) > 0:
            hi = mid
        else:
            lo = mid
    return -(lo + hi) / 2

volumes = [round(0.25 * i, 2) for i in range(0, 201)]
curve = [(v, ph_at(v)) for v in volumes]
v_eq = C_ACID * V_ACID / C_BASE
with open('titration_curve.csv', 'w', newline='') as handle:
    writer = csv.writer(handle)
    writer.writerow(['naoh_ml', 'ph'])
    writer.writerows((v, round(p, 4)) for v, p in curve)

print('equivalence volume: %.2f mL' % v_eq)
for label, v in (('start', 0.0), ('half-equivalence', v_eq / 2),
                 ('equivalence', v_eq), ('excess base', 40.0)):
    print('%-17s %6.2f mL  pH %.2f' % (label, v, ph_at(v)))
print('pKa from the half-equivalence point: %.2f (log10 Ka gives %.2f)'
      % (ph_at(v_eq / 2), -math.log10(KA)))
"""

_TITRATION_PLOT = _PLOT_GUARD + r"""
if plt is not None:
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    ax.plot([v for v, _ in curve], [p for _, p in curve], color='#2b6cb0', lw=1.6)
    ax.axvline(v_eq, color='0.6', ls='--', lw=0.9)
    ax.axhline(ph_at(v_eq / 2), color='0.8', ls=':', lw=0.9)
    ax.annotate('equivalence, pH %.2f' % ph_at(v_eq), (v_eq, ph_at(v_eq)),
                xytext=(v_eq + 2, ph_at(v_eq) - 2.2), fontsize=8,
                arrowprops={'arrowstyle': '->', 'lw': 0.8})
    ax.set_xlabel('0.1000 M NaOH added (mL)')
    ax.set_ylabel('pH')
    ax.set_title('Acetic acid titrated with NaOH')
    fig.tight_layout()
    fig.savefig('titration_curve.png', dpi=150)
    plt.close(fig)
    print('figure: titration_curve.png')
"""

_KM_COMPUTE = r"""
# Remission times (weeks) of 42 leukaemia patients, 6-mercaptopurine versus
# placebo (Freireich et al., Blood 1963, as tabulated by Gehan, Biometrika
# 1965). A trailing + marks a censored time: still in remission at last
# follow-up. Kaplan-Meier estimates and a log-rank test, by hand.
import csv, math

DRUG = '6 6 6 6+ 7 9+ 10 10+ 11+ 13 16 17+ 19+ 20+ 22 23 25+ 32+ 32+ 34+ 35+'
PLACEBO = '1 1 2 2 3 4 4 5 5 8 8 8 8 11 11 12 12 15 17 22 23'

def parse(text):
    return [(int(t.rstrip('+')), not t.endswith('+')) for t in text.split()]

groups = {'6-MP': parse(DRUG), 'placebo': parse(PLACEBO)}

def kaplan_meier(rows):
    survival, steps = 1.0, [(0, 1.0)]
    for time in sorted({t for t, event in rows if event}):
        at_risk = sum(1 for t, _ in rows if t >= time)
        events = sum(1 for t, e in rows if t == time and e)
        survival *= 1 - events / at_risk
        steps.append((time, survival))
    return steps

def median(steps):
    return next((t for t, s in steps if s <= 0.5), None)

curves = {name: kaplan_meier(rows) for name, rows in groups.items()}
for name, steps in curves.items():
    rows = groups[name]
    print('%-8s n=%d events=%d median remission=%s weeks'
          % (name, len(rows), sum(e for _, e in rows), median(steps)))

# Log-rank: observed minus expected events in the drug arm at each event time.
pooled = groups['6-MP'] + groups['placebo']
o_minus_e = variance = 0.0
for time in sorted({t for t, e in pooled if e}):
    n1 = sum(1 for t, _ in groups['6-MP'] if t >= time)
    n = sum(1 for t, _ in pooled if t >= time)
    d1 = sum(1 for t, e in groups['6-MP'] if t == time and e)
    d = sum(1 for t, e in pooled if t == time and e)
    o_minus_e += d1 - d * n1 / n
    if n > 1:
        variance += d * (n1 / n) * (1 - n1 / n) * (n - d) / (n - 1)
chi2 = o_minus_e ** 2 / variance
p_value = math.erfc(math.sqrt(chi2 / 2))
print('log-rank chi-square = %.2f (1 df), p = %.1e' % (chi2, p_value))

with open('kaplan_meier.csv', 'w', newline='') as handle:
    writer = csv.writer(handle)
    writer.writerow(['group', 'week', 'survival'])
    for name, steps in curves.items():
        writer.writerows((name, t, round(s, 4)) for t, s in steps)
"""

_KM_PLOT = _PLOT_GUARD + r"""
if plt is not None:
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    colours = {'6-MP': '#2b6cb0', 'placebo': '#c05621'}
    for name, steps in curves.items():
        xs, ys = [0], [1.0]
        for t, s in steps[1:]:
            xs += [t, t]
            ys += [ys[-1], s]
        last = max(t for t, _ in groups[name])
        xs.append(last)
        ys.append(ys[-1])
        ax.plot(xs, ys, color=colours[name], lw=1.6, label=name)
        censored = [t for t, e in groups[name] if not e]
        level = lambda t: [s for u, s in steps if u <= t][-1]
        ax.plot(censored, [level(t) for t in censored], '|', color=colours[name], ms=9)
    ax.set_xlabel('weeks in remission')
    ax.set_ylabel('proportion still in remission')
    ax.set_ylim(0, 1.05)
    ax.set_title('Kaplan-Meier: log-rank p = %.1e' % p_value)
    ax.legend()
    fig.tight_layout()
    fig.savefig('kaplan_meier.png', dpi=150)
    plt.close(fig)
    print('figure: kaplan_meier.png')
"""

_OSCILLATOR_COMPUTE = r"""
# A mass on a spring with damping: x'' + 2*zeta*w*x' + w^2*x = 0, x(0)=1,
# x'(0)=0, w = 2*pi rad/s, integrated with fourth-order Runge-Kutta and
# checked against the exact solution of the under-damped case.
import csv, math

W = 2 * math.pi
DT, STEPS = 0.001, 4000

def simulate(zeta):
    def accel(x, v):
        return -2 * zeta * W * v - W * W * x
    x, v, out = 1.0, 0.0, [(0.0, 1.0)]
    for i in range(1, STEPS + 1):
        k1x, k1v = v, accel(x, v)
        k2x, k2v = v + DT / 2 * k1v, accel(x + DT / 2 * k1x, v + DT / 2 * k1v)
        k3x, k3v = v + DT / 2 * k2v, accel(x + DT / 2 * k2x, v + DT / 2 * k2v)
        k4x, k4v = v + DT * k3v, accel(x + DT * k3x, v + DT * k3v)
        x += DT / 6 * (k1x + 2 * k2x + 2 * k3x + k4x)
        v += DT / 6 * (k1v + 2 * k2v + 2 * k3v + k4v)
        out.append((i * DT, x))
    return out

def exact_underdamped(zeta, t):
    wd = W * math.sqrt(1 - zeta ** 2)
    return math.exp(-zeta * W * t) * (math.cos(wd * t)
                                      + zeta * W / wd * math.sin(wd * t))

runs = {zeta: simulate(zeta) for zeta in (0.1, 1.0, 2.0)}
error = max(abs(x - exact_underdamped(0.1, t)) for t, x in runs[0.1])
print('largest RK4 error against the exact solution (zeta=0.1): %.1e' % error)
for zeta, trace in runs.items():
    late = [t for t, x in trace if abs(x) > 0.02]
    if late and late[-1] < trace[-1][0]:
        settled = 'within 2%% of rest after %.2f s' % late[-1]
    else:
        settled = 'still beyond 2%% at %.0f s' % trace[-1][0]
    print('zeta=%.1f  x(1 s)=%+.4f  %s' % (zeta, trace[1000][1], settled))

with open('damped_oscillator.csv', 'w', newline='') as handle:
    writer = csv.writer(handle)
    writer.writerow(['t_s'] + ['x_zeta_%s' % z for z in runs])
    for i in range(0, STEPS + 1, 10):
        writer.writerow([round(i * DT, 3)] + [round(runs[z][i][1], 6) for z in runs])
"""

_OSCILLATOR_PLOT = _PLOT_GUARD + r"""
if plt is not None:
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    labels = {0.1: 'under-damped (zeta = 0.1)', 1.0: 'critically damped (zeta = 1)',
              2.0: 'over-damped (zeta = 2)'}
    for zeta, trace in runs.items():
        ax.plot([t for t, _ in trace], [x for _, x in trace], lw=1.4, label=labels[zeta])
    ax.axhline(0, color='0.7', lw=0.8)
    ax.set_xlabel('time (s)')
    ax.set_ylabel('displacement x')
    ax.set_title('Damped oscillator, natural frequency 1 Hz')
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig('damped_oscillator.png', dpi=150)
    plt.close(fig)
    print('figure: damped_oscillator.png')
"""

_SCHELLING_COMPUTE = r"""
# Schelling's segregation model on a 30 x 30 grid that wraps at the edges:
# 45% red, 45% blue, 10% empty. An agent moves to a random empty cell while
# fewer than `tolerance` of its neighbours share its colour. A fixed seed
# makes the run repeatable.
import csv, random

SIZE, ROUNDS = 30, 30

def run(tolerance, seed=7):
    rng = random.Random(seed)
    cells = ['R'] * 405 + ['B'] * 405 + [None] * 90
    rng.shuffle(cells)
    grid = [cells[i * SIZE:(i + 1) * SIZE] for i in range(SIZE)]
    def neighbours(r, c):
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr or dc:
                    yield grid[(r + dr) % SIZE][(c + dc) % SIZE]
    def same_share(r, c):
        around = [n for n in neighbours(r, c) if n is not None]
        return sum(n == grid[r][c] for n in around) / len(around) if around else 1.0
    def mean_share():
        shares = [same_share(r, c) for r in range(SIZE) for c in range(SIZE) if grid[r][c]]
        return sum(shares) / len(shares)
    history = [mean_share()]
    for _ in range(ROUNDS):
        unhappy = [(r, c) for r in range(SIZE) for c in range(SIZE)
                   if grid[r][c] and same_share(r, c) < tolerance]
        empty = [(r, c) for r in range(SIZE) for c in range(SIZE) if grid[r][c] is None]
        rng.shuffle(unhappy)
        for r, c in unhappy:
            if not empty:
                break
            i = rng.randrange(len(empty))
            er, ec = empty[i]
            grid[er][ec], grid[r][c] = grid[r][c], None
            empty[i] = (r, c)
        history.append(mean_share())
    return history

results = {t: run(t) for t in (0.3, 0.5)}
for tolerance, history in results.items():
    print('wants >= %d%% alike: same-colour neighbours %.0f%% at the start, '
          '%.0f%% after %d rounds' % (tolerance * 100, history[0] * 100,
                                      history[-1] * 100, ROUNDS))
with open('schelling_segregation.csv', 'w', newline='') as handle:
    writer = csv.writer(handle)
    writer.writerow(['round', 'tolerance_0.3', 'tolerance_0.5'])
    for i in range(ROUNDS + 1):
        writer.writerow([i, round(results[0.3][i], 4), round(results[0.5][i], 4)])
"""

_SCHELLING_PLOT = _PLOT_GUARD + r"""
if plt is not None:
    fig, ax = plt.subplots(figsize=(6.4, 4.0))
    for tolerance, history in results.items():
        ax.plot(range(len(history)), [h * 100 for h in history], marker='o', ms=3,
                lw=1.4, label='wants at least %d%% alike' % (tolerance * 100))
    ax.set_xlabel('round')
    ax.set_ylabel('same-colour neighbours (%)')
    ax.set_ylim(40, 100)
    ax.set_title('Mild preferences, strong segregation (Schelling model)')
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig('schelling_segregation.png', dpi=150)
    plt.close(fig)
    print('figure: schelling_segregation.png')
"""

_RC_COMPUTE = r"""
# An RC low-pass filter, R = 1 kOhm and C = 100 nF. Its transfer function is
# H(jw) = 1 / (1 + jwRC); the -3 dB corner is found numerically on a
# logarithmic frequency sweep and compared with 1 / (2 pi R C).
import cmath, csv, math

R, C = 1.0e3, 100e-9
frequencies = [10 ** (1 + 4 * i / 400) for i in range(401)]
response = []
for f in frequencies:
    h = 1 / (1 + 1j * 2 * math.pi * f * R * C)
    response.append((f, 20 * math.log10(abs(h)), math.degrees(cmath.phase(h))))

corner = 1 / (2 * math.pi * R * C)
below, above = next((a, b) for a, b in zip(response, response[1:]) if b[1] <= -3.0103)
found = below[0] + (above[0] - below[0]) * (-3.0103 - below[1]) / (above[1] - below[1])
print('corner frequency 1/(2 pi R C): %.1f Hz' % corner)
print('-3 dB point found on the sweep: %.1f Hz' % found)
print('gain at 10x the corner: %.1f dB, phase %.1f deg'
      % (20 * math.log10(abs(1 / (1 + 10j))), math.degrees(cmath.phase(1 / (1 + 10j)))))
with open('rc_lowpass_response.csv', 'w', newline='') as handle:
    writer = csv.writer(handle)
    writer.writerow(['frequency_hz', 'gain_db', 'phase_deg'])
    writer.writerows((round(f, 3), round(g, 4), round(p, 3)) for f, g, p in response)
"""

_RC_PLOT = _PLOT_GUARD + r"""
if plt is not None:
    fig, (gain, phase) = plt.subplots(2, 1, figsize=(6.4, 5.0), sharex=True)
    gain.semilogx(frequencies, [g for _, g, _ in response], color='#2b6cb0', lw=1.5)
    gain.axvline(corner, color='0.6', ls='--', lw=0.9)
    gain.axhline(-3.0103, color='0.8', ls=':', lw=0.9)
    gain.set_ylabel('gain (dB)')
    gain.set_title('RC low-pass filter, corner %.0f Hz' % corner)
    phase.semilogx(frequencies, [p for _, _, p in response], color='#c05621', lw=1.5)
    phase.axvline(corner, color='0.6', ls='--', lw=0.9)
    phase.set_ylabel('phase (deg)')
    phase.set_xlabel('frequency (Hz)')
    fig.tight_layout()
    fig.savefig('rc_lowpass_bode.png', dpi=150)
    plt.close(fig)
    print('figure: rc_lowpass_bode.png')
"""


EXAMPLES: tuple[DisciplineExample, ...] = (
    DisciplineExample(
        key="chemistry_titration",
        field="chemistry",
        data=("spectra", "tables"),
        name={
            "en": "Chemistry: acid-base titration curve",
            "zh": "化学：酸碱滴定曲线",
        },
        prompt={
            "en": "Compute and plot the titration curve of 25 mL of 0.1 M acetic acid with "
            "0.1 M NaOH from the charge balance, and report the pH at the start, the "
            "half-equivalence point, the equivalence point and with excess base.",
            "zh": "用电荷平衡计算并绘制 25 mL 0.1 M 乙酸被 0.1 M NaOH 滴定的曲线，给出起点、"
            "半当量点、当量点和碱过量时的 pH。",
        },
        closing={
            "en": "The pH at half-equivalence is within a few hundredths of the pKa of "
            "acetic acid (4.74), and the equivalence point lies above 7 because acetate "
            "is a weak base.",
            "zh": "半当量点的 pH 与乙酸的 pKa（4.74）只差百分之几个单位；由于乙酸根是弱碱，"
            "当量点的 pH 高于 7。",
        },
        cells=(_TITRATION_COMPUTE, _TITRATION_PLOT),
        figure="titration_curve.png",
        table="titration_curve.csv",
    ),
    DisciplineExample(
        key="clinical_kaplan_meier",
        field="clinical",
        data=("tables", "time_series"),
        name={
            "en": "Clinical research: Kaplan-Meier survival curves",
            "zh": "临床研究：Kaplan-Meier 生存曲线",
        },
        prompt={
            "en": "Using the published 6-MP versus placebo remission times (Freireich 1963), "
            "estimate Kaplan-Meier curves for both arms, give the median remission "
            "times, and compare the arms with a log-rank test.",
            "zh": "用已发表的 6-MP 与安慰剂缓解时间数据（Freireich 1963），估计两组的 "
            "Kaplan-Meier 曲线，给出中位缓解时间，并用 log-rank 检验比较两组。",
        },
        closing={
            "en": "Remission lasts markedly longer on 6-MP than on placebo; the log-rank "
            "test makes the difference very unlikely to be chance.",
            "zh": "6-MP 组的缓解时间明显长于安慰剂组；log-rank 检验表明这一差异几乎不可能是偶然。",
        },
        cells=(_KM_COMPUTE, _KM_PLOT),
        figure="kaplan_meier.png",
        table="kaplan_meier.csv",
    ),
    DisciplineExample(
        key="physics_damped_oscillator",
        field="physics",
        data=("time_series",),
        name={
            "en": "Physics: damped oscillator simulation",
            "zh": "物理：阻尼振子模拟",
        },
        prompt={
            "en": "Simulate a damped harmonic oscillator at damping ratios 0.1, 1 and 2 "
            "with fourth-order Runge-Kutta, check the integrator against the exact "
            "under-damped solution, and plot the three motions.",
            "zh": "用四阶 Runge-Kutta 模拟阻尼比为 0.1、1 和 2 的阻尼谐振子，用欠阻尼情形的"
            "解析解检验积分精度，并画出三种运动。",
        },
        closing={
            "en": "Critical damping returns to rest fastest without overshoot; the "
            "integrator agrees with the exact solution to far better than plotting "
            "precision.",
            "zh": "临界阻尼在不越过平衡位置的前提下最快回到静止；积分结果与解析解的差距远小于"
            "作图精度。",
        },
        cells=(_OSCILLATOR_COMPUTE, _OSCILLATOR_PLOT),
        figure="damped_oscillator.png",
        table="damped_oscillator.csv",
    ),
    DisciplineExample(
        key="social_schelling",
        field="social_science",
        data=("survey", "tables"),
        name={
            "en": "Social science: Schelling segregation model",
            "zh": "社会科学：Schelling 隔离模型",
        },
        prompt={
            "en": "Run Schelling's segregation model on a 30 x 30 grid for agents who want "
            "at least 30% or 50% like neighbours, and plot how the share of same-colour "
            "neighbours changes over 30 rounds.",
            "zh": "在 30 × 30 的网格上运行 Schelling 隔离模型，个体希望邻居中至少 30% 或 50% "
            "与自己相同，画出 30 轮中同色邻居比例的变化。",
        },
        closing={
            "en": "Even a mild preference for like neighbours produces neighbourhoods far "
            "more segregated than anyone asked for.",
            "zh": "即使只是温和地偏好同类邻居，最终形成的街区也比任何个体期望的更隔离。",
        },
        cells=(_SCHELLING_COMPUTE, _SCHELLING_PLOT),
        figure="schelling_segregation.png",
        table="schelling_segregation.csv",
    ),
    DisciplineExample(
        key="engineering_rc_filter",
        field="engineering",
        data=("spectra", "time_series"),
        name={
            "en": "Engineering: RC low-pass filter response",
            "zh": "工程：RC 低通滤波器频率响应",
        },
        prompt={
            "en": "Compute the Bode magnitude and phase of an RC low-pass filter with "
            "R = 1 kOhm and C = 100 nF, find the -3 dB point on the sweep, and compare it "
            "with 1/(2 pi R C).",
            "zh": "计算 R = 1 kΩ、C = 100 nF 的 RC 低通滤波器的 Bode 幅频和相频响应，在扫频"
            "结果中找到 -3 dB 点，并与 1/(2πRC) 比较。",
        },
        closing={
            "en": "The -3 dB point found on the sweep matches 1/(2 pi R C), where the phase "
            "passes -45 degrees; above it the gain falls by 20 dB per decade.",
            "zh": "扫频找到的 -3 dB 点与 1/(2πRC) 一致，此处相位为 -45°；高于该频率后增益每十倍"
            "频程下降 20 dB。",
        },
        cells=(_RC_COMPUTE, _RC_PLOT),
        figure="rc_lowpass_bode.png",
        table="rc_lowpass_response.csv",
    ),
)

_BY_KEY = {example.key: example for example in EXAMPLES}

_COPY: dict[str, dict[str, str]] = {
    "en": {
        "done": "Done. Both cells ran on this computer; no model was called and no data "
        "left the machine.",
        "failed": "{failed} of {total} cells did not complete on this install:",
        "no_figure": "- _figure_: not drawn, because matplotlib is not installed in this "
        "Python. The table below is the result; install the science extra "
        '(`uv sync --extra science`, or `pip install "openai4s[science]"`) and run the '
        "examples again in a new install to get the figure.",
        "no_table": "- _table_: not written (the computing cell did not complete).",
        "materials": "**Materials**",
        "figure": "the figure",
        "table": "the computed values (CSV)",
        "closing": "The cells are in the Notebook above the message box; every file is "
        "also in the Files panel.",
    },
    "zh": {
        "done": "已完成。两个单元都在这台电脑上运行；没有调用模型，数据也没有离开本机。",
        "failed": "{total} 个单元中有 {failed} 个在这台机器上没有完成：",
        "no_figure": "- _图_：没有绘制，因为这个 Python 里没有安装 matplotlib。下面的表就是结果；"
        "安装 science 附加依赖（`uv sync --extra science`，或 `pip install "
        '"openai4s[science]"`）后在新的安装里重新运行示例即可得到图。',
        "no_table": "- _表_：没有写出（计算单元没有完成）。",
        "materials": "**产物**",
        "figure": "图",
        "table": "计算结果（CSV）",
        "closing": "已执行的单元在输入框上方的 Notebook 里；每个文件也都在文件面板中。",
    },
}


def _t(language: str, key: str) -> str:
    return _COPY["zh" if language == "zh" else "en"][key]


def _link(row: Mapping[str, Any], *, trusted_delivery: bool) -> str:
    name = str(row.get("filename") or "artifact")
    target = completion_artifact_url(
        artifact_id=row.get("artifact_id") or row.get("id"),
        filename=name,
        version_id=row.get("version_id") or row.get("latest_version_id"),
        trusted_delivery=trusted_delivery,
    )
    label = name.replace("[", "\\[").replace("]", "\\]")
    return f"[{label}]({target})" if target else f"**{label}**"


def summary_text(
    example: DisciplineExample,
    *,
    language: str,
    artifacts: list[Mapping[str, Any]],
    cell_failures: list[str],
    trusted_delivery: bool = False,
) -> str:
    """The closing message, listing only the files that were really written."""

    by_name = {str(row.get("filename") or ""): row for row in artifacts}
    header = (
        _t(language, "failed").format(
            failed=len(cell_failures), total=len(example.cells)
        )
        + "\n"
        + "\n".join(f"- {line}" for line in cell_failures)
        if cell_failures
        else _t(language, "done")
    )
    lines: list[str] = []
    figure = by_name.get(example.figure)
    if figure is not None:
        lines.append(
            f"- {_link(figure, trusted_delivery=trusted_delivery)} — {_t(language, 'figure')}"
        )
    elif not cell_failures:
        lines.append(_t(language, "no_figure"))
    table = by_name.get(example.table)
    if table is not None:
        lines.append(
            f"- {_link(table, trusted_delivery=trusted_delivery)} — {_t(language, 'table')}"
        )
    else:
        lines.append(_t(language, "no_table"))
    lang = "zh" if language == "zh" else "en"
    return "\n\n".join(
        [
            header,
            example.closing[lang],
            _t(language, "materials") + "\n" + "\n".join(lines),
            _t(language, "closing"),
        ]
    )


# --- seeding ------------------------------------------------------------------


def _recorded(store: Any) -> dict[str, str]:
    raw = store.get_setting(SETTING_KEY)
    try:
        row = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        row = {}
    return {str(k): str(v) for k, v in row.items()} if isinstance(row, dict) else {}


def seeded_frames(store: Any) -> dict[str, str]:
    """Example key -> its session, for the examples whose session still exists."""

    out: dict[str, str] = {}
    for key, frame_id in _recorded(store).items():
        if key in _BY_KEY and frame_id and store.get_frame(frame_id):
            out[key] = frame_id
    return out


def _ensure_project(store: Any) -> None:
    if not store.get_project(EXAMPLE_PROJECT):
        store.create_project(
            name="Example project",
            description="Sample project",
            project_id=EXAMPLE_PROJECT,
            is_example=True,
        )


def seed_one(
    example: DisciplineExample, runner: Any, *, language: str, model: str = ""
) -> dict[str, Any]:
    """Create the example's session and run its cells. No model call."""

    store = runner.store
    _ensure_project(store)
    lang = "zh" if language == "zh" else "en"
    frame_id = store.new_frame(
        kind="turn", project_id=EXAMPLE_PROJECT, status="done", model=model or None
    )
    store.update_frame(
        frame_id, name=example.name[lang], task_summary=example.prompt[lang]
    )
    emit: Callable[[dict], None] = runner.hub.emitter(frame_id)
    message = store.add_message(
        root_frame_id=frame_id,
        role="user",
        frame_id=frame_id,
        content=example.prompt[lang],
    )
    emit(
        {
            "type": "user_message",
            "frame_id": frame_id,
            "message_id": message.get("message_id"),
            "role": "user",
            "content": example.prompt[lang],
        }
    )
    failures: list[str] = []
    try:
        for index, code in enumerate(example.cells, start=1):
            label = f"cell {index}/{len(example.cells)}"
            try:
                outcome = runner.run_repl(
                    frame_id, EXAMPLE_PROJECT, code, origin="example"
                )
            except Exception as exc:  # noqa: BLE001 - reported in the session
                traceback.print_exc()
                failures.append(f"{label}: {type(exc).__name__}: {exc}")
                break
            cell = outcome.get("cell") if isinstance(outcome, dict) else None
            error = (cell or {}).get("error")
            if error:
                failures.append(f"{label}: {str(error).strip().splitlines()[-1]}")
                break
            if (isinstance(outcome, dict) and outcome.get("status") == "cancelled") or (
                cell or {}
            ).get("status") == "interrupted":
                failures.append(f"{label}: interrupted before completion")
                break
    finally:
        # Five examples must not leave five idle kernels behind.
        stop = getattr(runner, "stop_kernel", None)
        if callable(stop):
            try:
                stop(frame_id, EXAMPLE_PROJECT)
            except Exception:  # noqa: BLE001 - the session is complete either way
                traceback.print_exc()
    status = example_session.finish(
        store=store,
        emit=emit,
        frame_id=frame_id,
        failed_cells=len(failures),
        summary=summary_text(
            example,
            language=lang,
            artifacts=store.list_artifacts({"root_frame_id": frame_id}),
            cell_failures=failures,
            # A seeded example is not a turn's delivery: it links a file's
            # saved version where there is one, else the file, in any posture.
        ),
    )
    return {
        "key": example.key,
        "frame_id": frame_id,
        "status": status,
        "failed": len(failures),
    }


def seed(
    runner: Any, *, language: str, model: str = "", order: list[str] | None = None
) -> list[dict[str, Any]]:
    """Seed every example not seeded yet, in ``order`` (keys) when given."""

    store = runner.store
    done = seeded_frames(store)
    keys = [key for key in (order or []) if key in _BY_KEY]
    keys += [example.key for example in EXAMPLES if example.key not in keys]
    results: list[dict[str, Any]] = []
    for key in keys:
        if key in done:
            continue
        result = seed_one(_BY_KEY[key], runner, language=language, model=model)
        done[key] = result["frame_id"]
        # Recorded after each example, so a crash part-way keeps what ran.
        store.set_setting(SETTING_KEY, json.dumps(done, sort_keys=True))
        results.append(result)
    return results


class _SeedState:
    """One background seed per runner; reports what it is doing."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.error: str | None = None
        self.results: list[dict[str, Any]] | None = None

    def running(self) -> bool:
        with self.lock:
            return self.thread is not None and self.thread.is_alive()

    def start(
        self, runner: Any, *, language: str, model: str, order: list[str]
    ) -> bool:
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return False
            self.error = None
            self.results = None

            def _run() -> None:
                try:
                    results = seed(runner, language=language, model=model, order=order)
                    with self.lock:
                        self.results = results
                except Exception as exc:  # noqa: BLE001 - reported, never raised
                    with self.lock:
                        self.error = f"{type(exc).__name__}: {exc}"
                    traceback.print_exc()

            self.thread = threading.Thread(
                target=carry_context(_run),
                name="openai4s-example-disciplines",
                daemon=True,
            )
            self.thread.start()
            return True


_STATES_LOCK = threading.Lock()


def _state_for(runner: Any) -> _SeedState:
    with _STATES_LOCK:
        state = getattr(runner, "_example_disciplines_seed", None)
        if not isinstance(state, _SeedState):
            state = _SeedState()
            setattr(runner, "_example_disciplines_seed", state)
        return state


def catalog(store: Any) -> list[dict[str, Any]]:
    """What the UI lists: each example, who it suits, and its session if seeded."""

    done = seeded_frames(store)
    return [
        {
            "key": example.key,
            "field": example.field,
            "data": list(example.data),
            "name": dict(example.name),
            "frame_id": done.get(example.key),
        }
        for example in EXAMPLES
    ]


def start(runner: Any, *, language: str, model: str, order: list[str]) -> bool:
    """Seed the missing examples on a background thread; False if one runs."""

    return _state_for(runner).start(runner, language=language, model=model, order=order)


def status(runner: Any) -> dict[str, Any]:
    """The examples, their sessions, and how the seed in this daemon is doing."""

    state = _state_for(runner)
    with state.lock:
        error, results = state.error, state.results
    return {
        "project_id": EXAMPLE_PROJECT,
        "examples": catalog(runner.store),
        "running": state.running(),
        "error": error,
        "results": results,
    }


__all__ = [
    "EXAMPLES",
    "EXAMPLE_PROJECT",
    "catalog",
    "seed",
    "seed_one",
    "seeded_frames",
    "start",
    "status",
    "summary_text",
]
