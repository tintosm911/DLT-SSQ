"""
号码池 → 组合推算 (带冷热分层 + 期望值核算 + 联合概率枚举)
===========================================================
★ 用途:
  给你一个号码池, 按最近 N 期的冷热画像生成 M 组号码组合,
  每组标注冷热结构, 并把**期望值与联合中奖率**一起算清楚。

★ 诚实设计 (重要):
  1. 号码本身**没有预测力** —— 已用全历史滚动检验证明 (见
     scripts/hot_predictive_rolling.py)。冷热只用来**分层结构**,
     不是用来"提高命中率"。
  2. 但**号码池大小**直接决定中奖率上限, 而且这跟选哪几个号无关。
     所以本脚本必须同时给出: 每注期望、整批期望、整批联合中奖率。
  3. 越界号码会被**直接剔除并打印** (双色球红球 33 / 蓝球 16 /
     大乐透前区 35 / 后区 12) —— 静默混入会让注数和概率全错。

用法:
  python scripts/pool_combos.py --front-pool "2 5 6 7 11 12" \\
      --back-pool "1 3 5 8 11 19 26 28" --game dlt --n 20 --window 100
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from itertools import combinations
from math import sqrt
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

import numpy as np

from data.games import get_game

DB = PROJECT_ROOT / 'data-raw' / 'lottery.db'

GAME_LIMIT = {
    'dlt': dict(front_hi=35, front_n=5, back_hi=12, back_n=2,
                front_label='前区', back_label='后区'),
    'ssq': dict(front_hi=33, front_n=6, back_hi=16, back_n=1,
                front_label='红球', back_label='蓝球'),
}


def load(game, n):
    con = sqlite3.connect(str(DB))
    rows = con.execute(
        'SELECT period, draw_date, front_numbers, back_numbers FROM draws '
        'WHERE game=? ORDER BY period DESC LIMIT ?', (game, n)).fetchall()
    con.close()
    rows.reverse()
    out = []
    for p, d, f, b in rows:
        try:
            out.append((p, d, [int(x) for x in json.loads(f)],
                        [int(x) for x in json.loads(b)]))
        except Exception:
            pass
    return out


def zone_stats(draws, zone, hi, cnt_n):
    c = Counter()
    for _p, _d, f, b in draws:
        c.update(f if zone == 'front' else b)
    W = len(draws)
    exp = W * cnt_n / hi
    sd = sqrt(W * (cnt_n / hi) * (1 - cnt_n / hi))
    miss = {x: 0 for x in range(1, hi + 1)}
    for _p, _d, f, b in draws:
        nums = f if zone == 'front' else b
        for x in range(1, hi + 1):
            miss[x] = 0 if x in nums else miss[x] + 1
    return {x: (c.get(x, 0), (c.get(x, 0) - exp) / sd, miss.get(x, 0))
            for x in range(1, hi + 1)}


def win_mask(f, b):
    """f=前区命中数, b=后区命中数 → 是否中奖 (numpy)"""
    return ((f >= 3) | ((f == 2) & (b >= 1))
            | ((f == 1) & (b == 2)) | ((f == 0) & (b == 2)))


def enumerate_expect(tickets, fhi, fn, bhi, bn):
    """全枚举 (前区组合 × 后区组合) → (单注中奖率, 整批联合中奖率,
    单注期望返奖, 整批期望返奖)"""
    front = np.array(list(combinations(range(1, fhi + 1), fn)), dtype=np.int8)
    back = np.array(list(combinations(range(1, bhi + 1), bn)), dtype=np.int8)
    NF, NB = len(front), len(back)
    cnt = np.zeros((NF, fhi), dtype=np.int8)
    for i in range(fn):
        cnt[np.arange(NF), front[:, i] - 1] = 1
    cntb = np.zeros((NB, bhi), dtype=np.int8)
    for i in range(bn):
        cntb[np.arange(NB), back[:, i] - 1] = 1

    F = np.empty((len(tickets), NF), dtype=np.int8)
    B = np.empty((len(tickets), NB), dtype=np.int8)
    for j, (fr, bk) in enumerate(tickets):
        F[j] = cnt[:, [x - 1 for x in fr]].sum(axis=1)
        B[j] = cntb[:, [x - 1 for x in bk]].sum(axis=1)

    per_hit = np.zeros(len(tickets))
    joint_hit = 0          # ★ 对每个 (前区组合, 后区组合) 分别判定"至少一注中"
    for bi in range(NB):
        Bi = B[:, bi].astype(np.int16)[:, None]
        win = win_mask(F.astype(np.int16), Bi)     # (n_tickets, NF)
        per_hit += win.sum(axis=1)
        # ⚠ 不能写成 `any_hit |= win.any(axis=0)` 再最后 sum:
        #   那是"存在某个(前区,后区)组合让某注中奖" —— 对任意前区组合都必然成立
        #   (总能找到一个后区组合让它中), 恒等于 1/NB, 毫无意义。
        #   正确: 对**每一个**开奖号组合分别判定"至少中一注中奖", 再累加数量。
        joint_hit += int(win.any(axis=0).sum())
    total = NF * NB
    single_rate = per_hit / total
    joint_rate = joint_hit / total
    # 自检: 联合事件 ⊇ 单注事件 → 联合中奖率必须 >= 任一单注中奖率
    assert joint_rate >= single_rate.max() - 1e-12, (
        f'联合中奖率 {joint_rate:.6%} < 单注中奖率 {single_rate.max():.6%} '
        f'→ 联合统计逻辑有 bug')
    return single_rate, joint_rate, total


def main():
    ap = argparse.ArgumentParser(description='号码池 → 组合推算')
    ap.add_argument('--game', default='dlt', choices=['dlt', 'ssq'])
    ap.add_argument('--front-pool', required=True)
    ap.add_argument('--back-pool', required=True)
    ap.add_argument('--n', type=int, default=20, help='生成几组')
    ap.add_argument('--window', type=int, default=100, help='冷热统计窗口期数')
    ap.add_argument('--out', default='', help='输出到文件 (txt)')
    args = ap.parse_args()

    lim = GAME_LIMIT[args.game]
    fp = [int(x) for x in args.front_pool.replace(',', ' ').split()]
    bp = [int(x) for x in args.back_pool.replace(',', ' ').split()]

    print()
    print('=' * 78)
    print(f'  号码池组合推算 · {"超级大乐透" if args.game == "dlt" else "双色球"}'
          f' · 窗口 {args.window} 期')
    print('=' * 78)

    # ---- 越界检查 (静默混入会让注数和中奖率全错) ----
    bad_f = [x for x in fp if x > lim['front_hi'] or x < 1]
    bad_b = [x for x in bp if x > lim['back_hi'] or x < 1]
    if bad_f:
        print(f'  ⚠️  {lim["front_label"]}越界 (合法 1-{lim["front_hi"]}): '
              f'{bad_f} → 已剔除')
        fp = [x for x in fp if x not in bad_f]
    if bad_b:
        print(f'  ⚠️  {lim["back_label"]}越界 (合法 1-{lim["back_hi"]}): '
              f'{bad_b} → 已剔除')
        bp = [x for x in bp if x not in bad_b]

    draws = load(args.game, args.window)
    if not draws:
        print('  ❌ 本地库没有该彩种数据')
        return 1
    fs = zone_stats(draws, 'front', lim['front_hi'], lim['front_n'])
    bs = zone_stats(draws, 'back', lim['back_hi'], lim['back_n'])
    last = draws[-1]
    print(f'\n  样本 {len(draws)} 期 ({draws[0][0]} ~ {last[0]})')
    print(f'  最近一期 {last[0]} ({last[1]}): '
          f'{lim["front_label"]} {" ".join(f"{v:02d}" for v in last[2])}'
          f'  +  {lim["back_label"]} {" ".join(f"{v:02d}" for v in last[3])}')

    # ---- 冷热画像 ----
    print(f'\n  ── {lim["front_label"]}池冷热 (z = 标准差倍数) ──')
    print(f'    {"号":<6}{"出现":>6}{"期望":>8}{"z":>8}{"现遗漏":>9}')
    for x in sorted(fp, key=lambda v: -fs[v][1]):
        cnt, z, mi = fs[x]
        exp = len(draws) * lim['front_n'] / lim['front_hi']
        print(f'    {x:>4}  {cnt:>6}{exp:>8.1f}{z:>8.2f}{mi:>9}')
    print(f'\n  ── {lim["back_label"]}池冷热 ──')
    print(f'    {"号":<6}{"出现":>6}{"期望":>8}{"z":>8}{"现遗漏":>9}')
    for x in sorted(bp, key=lambda v: -bs[v][1]):
        cnt, z, mi = bs[x]
        exp = len(draws) * lim['back_n'] / lim['back_hi']
        print(f'    {x:>4}  {cnt:>6}{exp:>8.1f}{z:>8.2f}{mi:>9}')

    # ---- 生成全部组合 ----
    fcombs = list(combinations(fp, lim['front_n']))
    bcombs = list(combinations(bp, lim['back_n']))
    print(f'\n  组合空间: {lim["front_label"]} C({len(fp)},{lim["front_n"]})'
          f'={len(fcombs)} × {lim["back_label"]} C({len(bp)},{lim["back_n"]})'
          f'={len(bcombs)} → 共 {len(fcombs) * len(bcombs)} 注可选')

    def fz(c):
        return sum(fs[x][1] for x in c)

    def bz(c):
        return sum(bs[x][1] for x in c)

    # ---- 分层挑 20 组 ----
    last_f, last_b = set(last[2]), set(last[3])
    pool = []
    for fc in fcombs:
        for bc in bcombs:
            pool.append((fc, bc, fz(fc), bz(bc)))
    pool.sort(key=lambda x: -(x[2] + x[3]))
    hot_first = sorted(pool, key=lambda x: -(x[2] + x[3]))
    cold_first = sorted(pool, key=lambda x: (x[2] + x[3]))
    hot_f = {frozenset(c[0]) for c in pool[:max(1, len(pool) // 6)]}
    cold_f = {frozenset(c[0]) for c in pool[-max(1, len(pool) // 6):]}
    hot_b = {frozenset(c[1]) for c in pool[:max(1, len(pool) // 6)]}
    cold_b = {frozenset(c[1]) for c in pool[-max(1, len(pool) // 6):]}

    buckets = {
        'A 昨日号优先': [],
        'B 偏热结构': [],
        'C 偏冷结构': [],
        'D 冷热交叉': [],
    }
    used = set()

    def take(bucket, pred):
        for item in bucket:
            k = (item[0], item[1])
            if k in used:
                continue
            if pred(item):
                used.add(k)
                bucket.append(item)
                return True
        return False

    # A: 前区含昨日池内号 且 后区含昨日池内号
    for item in hot_first:
        if len(buckets['A 昨日号优先']) >= max(4, args.n // 5):
            break
        fc, bc = item[0], item[1]
        if (set(fc) & last_f) and (set(bc) & last_b):
            used.add((fc, bc))
            buckets['A 昨日号优先'].append(item)

    # B: 前区热 且 后区热
    for item in hot_first:
        if len(buckets['B 偏热结构']) >= max(4, args.n // 5):
            break
        if frozenset(item[0]) in hot_f and frozenset(item[1]) in hot_b:
            used.add((item[0], item[1]))
            buckets['B 偏热结构'].append(item)

    # C: 前区冷 且 后区冷
    for item in cold_first:
        if len(buckets['C 偏冷结构']) >= max(4, args.n // 5):
            break
        if frozenset(item[0]) in cold_f and frozenset(item[1]) in cold_b:
            used.add((item[0], item[1]))
            buckets['C 偏冷结构'].append(item)

    # D: 其余按 z 总分从高到低补齐
    for item in hot_first:
        if len(buckets['D 冷热交叉']) >= args.n:
            break
        if (item[0], item[1]) in used:
            continue
        used.add((item[0], item[1]))
        buckets['D 冷热交叉'].append(item)

    chosen = []
    for name, items in buckets.items():
        chosen.extend((name, it) for it in items)
    chosen = chosen[:args.n]

    # ---- 输出 ----
    fl = lim['front_label']
    bl = lim['back_label']
    print()
    print('=' * 78)
    print(f'  {args.n} 组推算结果')
    print('=' * 78)
    print(f'  {"#":<4}{"档位":<14}{fl:<20}{bl:<8}{"z和":>7}{"昨日号":>14}')
    lines = []
    tickets = []
    for i, (name, item) in enumerate(chosen, 1):
        fc, bc, fzs, bzs = item
        yst = []
        if set(fc) & last_f:
            yst.append(fl + ','.join(
                f'{x:02d}' for x in sorted(set(fc) & last_f)))
        if set(bc) & last_b:
            yst.append(bl + ','.join(
                f'{x:02d}' for x in sorted(set(bc) & last_b)))
        ys = ' '.join(yst) if yst else '-'
        fs_s = ' '.join(f'{x:02d}' for x in fc)
        bs_s = ' '.join(f'{x:02d}' for x in bc)
        zsum = fzs + bzs
        print(f'  {i:<4}{name:<14}{fs_s:<20}{bs_s:<8}{zsum:>7.2f}   {ys}')
        lines.append(f'{i:>2}. [{name}] {fs_s} + {bs_s}   '
                     f'z={zsum:+.2f}   昨日命中: {ys}')
        tickets.append((fc, bc))

    # ---- 期望与联合概率 ----
    print()
    print('  ── 期望核算 (全枚举 C(front)×C(back)) ──')
    single_rate, joint_rate, total_combos = enumerate_expect(
        tickets, lim['front_hi'], lim['front_n'],
        lim['back_hi'], lim['back_n'])
    price = get_game(args.game).ticket_price
    from data.pick_advisor import calc_expected_prize, Pick
    exp_prize, exp_net, _k, _fp = calc_expected_prize(
        args.game, Pick(front=[1] * lim['front_n'], back=[1] * lim['back_n']))
    n_bets = len(tickets)
    print(f'    枚举组合数: {total_combos:,}')
    print(f'    单注中奖率: {single_rate[0] * 100:.4f}%  (所有 {n_bets} 注相同)')
    print(f'    整批 {n_bets} 注联合中奖率: {joint_rate * 100:.4f}%')
    print(f'    单注期望返奖: {exp_prize:.4f} 元 | 期望净: {exp_net:+.4f} 元')
    print(f'    整批投入: {n_bets * price:.0f} 元 | '
          f'期望返奖: {exp_prize * n_bets:.2f} 元 | '
          f'期望净: {exp_net * n_bets:+.2f} 元')
    print(f'    整批全灭概率: {(1 - joint_rate) * 100:.2f}%')

    # ★ 等效独立注数: 这批注实际只值多少注"互不相关"的随机单式?
    import math
    s0 = float(single_rate[0])
    if 0 < s0 < 1 and 0 < joint_rate < 1:
        equiv = math.log(1 - joint_rate) / math.log(1 - s0)
        indep_joint = 1 - (1 - s0) ** n_bets
        print()
        print('    ★ 等效独立注数 (这批注实际只值多少注互不相关的随机单式):')
        print(f'      本批 {n_bets} 注 (号码池只有 {len(fcombs)}x'
              f'{len(bcombs)}={len(fcombs) * len(bcombs)} 种可选)'
              f'  联合中奖率 {joint_rate * 100:.2f}%')
        print(f'      等效于 {equiv:.2f} 注独立随机单式')
        print(f'      若同样 {n_bets} 注号码互不相关: 联合中奖率应为 '
              f'{indep_joint * 100:.2f}%')
        print(f'      → 差距 {indep_joint * 100 - joint_rate * 100:.2f} 个百分点, '
              f'**成本一样 ({n_bets * price:.0f} 元)**')
        print('      ★ 结论: 加注数几乎没有收益 (号码池太小, 注与注高度相关),')
        print('        真正的杠杆是**扩大号码池** —— 但那会等比例加大投入,')
        print('        期望值依然是每注 {0:+.4f} 元.'.format(exp_net))

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        body = [f'号码池推算 · {"超级大乐透" if args.game == "dlt" else "双色球"}'
                f' · 窗口 {args.window} 期 · 生成 {n_bets} 组',
                f'样本 {draws[0][0]} ~ {last[0]} | 最近一期 '
                f'{lim["front_label"]} {" ".join(f"{v:02d}" for v in last[2])} '
                f'+ {lim["back_label"]} {" ".join(f"{v:02d}" for v in last[3])}',
                '',
                *lines, '',
                f'单注中奖率 {single_rate[0] * 100:.4f}% | '
                f'整批联合中奖率 {joint_rate * 100:.4f}% | '
                f'整批全灭概率 {(1 - joint_rate) * 100:.2f}%',
                f'整批投入 {n_bets * price:.0f} 元 | '
                f'期望返奖 {exp_prize * n_bets:.2f} 元 | '
                f'期望净 {exp_net * n_bets:+.2f} 元']
        out.write_text('\n'.join(body) + '\n', encoding='utf-8')
        print(f'\n  已写出: {out}')
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
