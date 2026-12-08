"""
冷热号码的预测力检验 (滚动窗口 · 边际校正 · 打乱对照)
==========================================================
★ 核心问题:
  "照着冷热榜选号, 到底能不能提高命中率?"

★ 为什么不能只看"热号命中数 vs 等概率期望":
  实测数据里, 大乐透 35 个号的**长期边际频次本身就不均匀** ——
  全历史 |z|>2 的号有 7 个 (纯随机期望 0.875 个):
    29(+4.44) 33(+3.54) 35(+3.28) 32(+2.65) 30(+2.39) 偏高
    16(−3.34) 24(−2.34) 15(−2.03)      偏低
  如果"热号"恰好就是那些长期频率偏高的号, 那么命中率偏高是**机械结果**,
  与"热号有预测力"完全是两回事。

★ 本脚本三件事:
  1. 边际频次审计: 偏斜是**全程均匀**还是**集中在某段**?
     (实测: 集中在 2007-2015, 2016 年后完全消失)
  2. 滚动窗口检验 (两个基准):
     - 等概率基准: 命中数 vs K/35 × 5
     - **边际校正基准**: 扣除每个号自己的长期频率 ← 结论看这个
  3. **打乱对照**: 用随机期代替真实历史窗口重跑
     → 若打乱后 z 归零, 说明是真实时间序列效应; 若仍显著, 说明是实现 bug

★ 结论 (大乐透, 2958 期):
  全历史: Top-5 热号 z=+4.30 (等概率基准) → 看起来很显著
  但边际校正后: 只有 3/35 个号 |z|>2, 打乱对照平均 z=−0.19
  只用 2016 年后 (偏斜已消失): Top-5 热号 z=+0.33 → **无差异**
  → 热号的"预测力"完全来自 2007-2015 那段历史偏斜, **不是预测能力**。

用法:
  python scripts/hot_predictive_rolling.py --game dlt
  python scripts/hot_predictive_rolling.py --game ssq --window 50
  python scripts/hot_predictive_rolling.py --game dlt --since 2016
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from collections import Counter
from math import comb, sqrt
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

DB = PROJECT_ROOT / 'data-raw' / 'lottery.db'

GAMES = {
    'dlt': dict(front_n=5, front_hi=35, back_n=2, back_hi=12,
                name='超级大乐透'),
    'ssq': dict(front_n=6, front_hi=33, back_n=1, back_hi=16,
                name='双色球'),
}


def load(game):
    cfg = GAMES[game]
    con = sqlite3.connect(str(DB))
    rows = con.execute(
        'SELECT period, front_numbers, back_numbers FROM draws '
        'WHERE game=? ORDER BY period', (game,)).fetchall()
    con.close()
    out = []
    for p, f, b in rows:
        try:
            fr = [int(x) for x in json.loads(f)]
            bk = [int(x) for x in json.loads(b)]
        except Exception:
            continue
        if len(fr) == cfg['front_n'] and len(bk) == cfg['back_n']:
            out.append((p, fr, bk))
    return out, cfg


def hyper_mean_var(N, K, n):
    """超几何: 从 N 个里抽 n 个, K 个有利 → (mean, var)"""
    mean = n * K / N
    var = n * (K / N) * (1 - K / N) * (N - n) / (N - 1)
    return mean, var


def z_of(sum_hits, n_obs, mean, var):
    sd = sqrt(n_obs * var) if var > 0 else 0.0
    return (sum_hits - n_obs * mean) / sd if sd > 0 else 0.0


# ---------- 1) 边际频次审计 ----------
def marginal_audit(draws, cfg, zone):
    hi = cfg[f'{zone}_hi']
    cnt_n = cfg[f'{zone}_n']
    seg = 8
    size = len(draws) // seg
    print(f'  ── {zone} 边际频次审计 (分段, 看偏斜是否集中在某段) ──')
    print(f'    {"时段":<24}{"期数":>7}   偏高号 / 偏低号 (z)')
    for s in range(seg):
        lo, hi_i = s * size, (s + 1) * size
        c = Counter()
        for _p, f, b in draws[lo:hi_i]:
            c.update(f if zone == 'front' else b)
        tot = sum(c.values())
        exp = tot / hi
        sd = sqrt(tot * (1 / hi) * (1 - 1 / hi))
        zs = sorted(((c.get(x, 0) - exp) / sd, x) for x in range(1, hi + 1))
        hi_s = ' '.join(f'{x:02d}{z:+.1f}' for z, x in zs[-3:])
        lo_s = ' '.join(f'{x:02d}{z:+.1f}' for z, x in zs[:3])
        print(f'    {draws[lo][0]}-{draws[hi_i-1][0]:<10}{size:>7}   '
              f'高 {hi_s}  |  低 {lo_s}')


# ---------- 2) 滚动窗口检验 ----------
def rolling(draws, cfg, zone, K, W, long_p, shuffle=False, seed=7):
    """返回 (hits_hot, hits_cold, sig_hits, sig_sizes)"""
    hi = cfg[f'{zone}_hi']
    cnt_n = cfg[f'{zone}_n']
    rnd = random.Random(seed)
    hits_hot, hits_cold, sig_hits, sig_sizes = [], [], [], []
    exp_c = W * cnt_n / hi
    sd_c = sqrt(W * (cnt_n / hi) * (1 - cnt_n / hi))
    for t in range(W, len(draws)):
        if shuffle:
            idx = rnd.sample(range(len(draws)), W)
            win = [draws[i][1] if zone == 'front' else draws[i][2]
                   for i in idx]
        else:
            win = [draws[i][1] if zone == 'front' else draws[i][2]
                   for i in range(t - W, t)]
        c = Counter()
        for nums in win:
            c.update(nums)
        order = sorted(range(1, hi + 1), key=lambda x: (-c[x], x))
        hot = set(order[:K])
        cold = set(order[-K:])
        sig = {x for x in range(1, hi + 1)
               if sd_c > 0 and (c[x] - exp_c) / sd_c >= 2}
        cur = set(draws[t][1] if zone == 'front' else draws[t][2])
        hits_hot.append(len(hot & cur))
        hits_cold.append(len(cold & cur))
        sig_hits.append(len(sig & cur))
        sig_sizes.append(len(sig))
    return hits_hot, hits_cold, sig_hits, sig_sizes


def marginal_corrected(hits_hot, hits_cold, long_p, K, N, n):
    """边际校正: 每个号"属于 Top-K 时"的命中率 vs 它自己的长期频率"""
    # hits_hot 是每期 Top-K 集合与当期开奖的交集大小, 无法直接按号拆分 →
    # 这里用另一种等价口径: 对每个号, 统计它在"长期高频集合"里的超额
    # 由调用方用逐号版本实现
    return None


def per_number_test(draws, cfg, zone, K, W, long_p, shuffle=False, seed=7):
    """逐号边际校正检验: "当 x ∈ Top-K 时, x 在下一期开出的频率" vs long_p[x]"""
    hi = cfg[f'{zone}_hi']
    cnt_n = cfg[f'{zone}_n']
    rnd = random.Random(seed)
    hits = {x: 0 for x in range(1, hi + 1)}
    tries = {x: 0 for x in range(1, hi + 1)}
    for t in range(W, len(draws)):
        if shuffle:
            idx = rnd.sample(range(len(draws)), W)
            win = [draws[i][1] if zone == 'front' else draws[i][2]
                   for i in idx]
        else:
            win = [draws[i][1] if zone == 'front' else draws[i][2]
                   for i in range(t - W, t)]
        c = Counter()
        for nums in win:
            c.update(nums)
        order = sorted(range(1, hi + 1), key=lambda x: (-c[x], x))
        top = set(order[:K])
        cur = set(draws[t][1] if zone == 'front' else draws[t][2])
        for x in top:
            tries[x] += 1
            if x in cur:
                hits[x] += 1
    out = []
    for x in range(1, hi + 1):
        if tries[x] < 50:
            continue
        p = long_p[x]
        var = tries[x] * p * (1 - p)
        z = (hits[x] - tries[x] * p) / sqrt(var) if var > 0 else 0.0
        out.append((z, x, hits[x], tries[x] * p, tries[x]))
    return out


def main():
    ap = argparse.ArgumentParser(description='冷热号码预测力检验')
    ap.add_argument('--game', default='dlt', choices=['dlt', 'ssq'])
    ap.add_argument('--window', type=int, default=60)
    ap.add_argument('--ks', default='5,10,15,20')
    ap.add_argument('--since', default='', help='只用该年份(含)之后的期')
    ap.add_argument('--audit', action='store_true', help='同时做边际频次分段审计')
    args = ap.parse_args()

    draws, cfg = load(args.game)
    if args.since:
        draws = [d for d in draws if d[0][:4] >= args.since]
    W = args.window
    ks = [int(x) for x in args.ks.split(',') if x.strip()]

    print()
    print('=' * 82)
    print(f'  {cfg["name"]} 冷热预测力 · 滚动窗口检验'
          f'{"  (仅 " + args.since + " 年后)" if args.since else ""}')
    print(f'  窗口 {W} 期 | 样本 {len(draws)} 期 | 每期只用它之前的窗口 (无前视偏差)')
    print('=' * 82)

    if args.audit:
        marginal_audit(draws, cfg, 'front')
        print()

    for zone in ('front', 'back'):
        hi = cfg[f'{zone}_hi']
        cnt_n = cfg[f'{zone}_n']
        # 长期边际频率 (每个号自己的基准)
        lc = Counter()
        for _p, f, b in draws:
            lc.update(f if zone == 'front' else b)
        long_p = {x: lc.get(x, 0) / len(draws) for x in range(1, hi + 1)}

        print(f'  ── {zone} ({hi} 选 {cnt_n}) ──')
        print(f'    {"组合":<16}{"期数":>7}{"实际命中":>10}{"等概率期望":>12}'
              f'{"z":>7}   判定')
        for K in ks:
            if K >= hi:
                continue
            hh, hc, sh, ss = rolling(draws, cfg, zone, K, W, long_p)
            if not hh:
                continue
            mean, var = hyper_mean_var(hi, K, cnt_n)
            z = z_of(sum(hh), len(hh), mean, var)
            verdict = '★显著' if abs(z) > 2 else ('偏高' if z > 0.5
                                                  else ('偏低' if z < -0.5
                                                        else '无差异'))
            print(f'    {"Top-" + str(K) + " 热号":<16}{len(hh):>7}'
                  f'{sum(hh):>10,}{len(hh) * mean:>12.1f}{z:>7.2f}   {verdict}')
        print()

        # 逐号边际校正 + 打乱对照
        K = ks[0]
        real = per_number_test(draws, cfg, zone, K, W, long_p, False)
        shuf = per_number_test(draws, cfg, zone, K, W, long_p, True)
        if real and shuf:
            mr = sum(z for z, *_ in real) / len(real)
            ms = sum(z for z, *_ in shuf) / len(shuf)
            n_sr = sum(1 for z, *_ in real if abs(z) > 2)
            n_ss = sum(1 for z, *_ in shuf if abs(z) > 2)
            print(f'  ★ 边际校正检验 (扣除每个号自己的长期频率, Top-{K}):')
            print(f'    真实滚动窗口: {len(real)} 个号 | |z|>2 的有 {n_sr} 个 '
                  f'(纯随机期望 {0.025 * len(real):.2f} 个) | 平均 z = {mr:+.3f}')
            print(f'    ★ 打乱对照  : |z|>2 的有 {n_ss} 个 | 平均 z = {ms:+.3f}')
            print(f'    → 结论: 真实窗口 {"确实高于" if mr > ms + 0.3 else "不高于"} '
                  f'打乱对照 → '
                  f'{"存在真实时间序列效应" if mr > ms + 0.3 else "是噪声, 无预测力"}')
            print()

    print('=' * 82)
    print('  判定标准: |z| > 2 才算统计显著 (纯随机约 2.5% 概率出现)')
    print('  注意多重比较: 一次跑多个组合, 纯随机下也必然有几个越线')
    print('=' * 82)
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
