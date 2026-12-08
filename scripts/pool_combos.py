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
from collections import Counter, defaultdict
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
    ap.add_argument('--yesterday-weight', type=float, default=0.5,
                    help='昨日开出号的加权 (0=只看冷热, 越大越优先昨日号)')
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

    # ---- 挑选策略 (v3.4.1 修正) ----
    # 教训: 按 z 排序轮转会让**后区组合被锁死在前几名** —— 后区只有 4/10 种
    #   被覆盖, 整批联合中奖率从 25.00% 掉到 17.24% (等效独立注数 4.17→2.74)。
    #   联合中奖率直接反映"中奖格局的多样性": 注之间的中奖事件重叠越少, 联合越高。
    # 策略: **后区组合全覆盖优先** (每种后区尽量各占一席), 前区在其余空间里均衡分配。
    last_f, last_b = set(last[2]), set(last[3])
    y_weight = args.yesterday_weight
    pool = []
    for fc in fcombs:
        for bc in bcombs:
            yf = len(set(fc) & last_f)
            yb = len(set(bc) & last_b)
            fzs, bzs = fz(fc), bz(bc)
            pool.append((fc, bc, fzs, bzs, yf, yb,
                         fzs + bzs + y_weight * (yf + yb)))
    by_back = defaultdict(list)
    for item in pool:
        by_back[item[1]].append(item)
    for k in by_back:
        by_back[k].sort(key=lambda x: -x[6])
    back_keys = sorted(by_back, key=lambda bc: -by_back[bc][0][6])

    chosen = []
    fc_used = Counter()
    rounds = max(1, -(-args.n // len(back_keys)))     # 向上取整
    for _r in range(rounds):
        for bk in back_keys:
            if len(chosen) >= args.n:
                break
            # 该后区组内: 选"前区占用最少"的 (均衡), 同占用时取分高的
            cand = min(by_back[bk],
                       key=lambda it: (fc_used[frozenset(it[0])], -it[6]))
            chosen.append(cand)
            fc_used[frozenset(cand[0])] += 1
    chosen = chosen[:args.n]
    # 重复检查: 组合空间不够时会选到重复注 → 必须报警 (重复注 = 白买)
    seen_tk = Counter((it[0], it[1]) for it in chosen)
    dupes = [k for k, v in seen_tk.items() if v > 1]
    if dupes:
        print(f'\n  ⚠️ 组合空间不足: 只有 {len(fcombs) * len(bcombs)} 种可选, '
              f'要选 {args.n} 组 → 出现 {len(dupes)} 种重复注')
        print(f'     重复的注: ' + ' | '.join(
            f'{" ".join(f"{x:02d}" for x in fc)} + '
            f'{" ".join(f"{x:02d}" for x in bc)}' for fc, bc in dupes[:6]))
        print(f'     ★ 重复注 = 同一注买两次, 白花的钱。要 {args.n} 组就'
              f'必须扩号码池。')

    # ---- 档位: 按 z 总分分 4 档 (不含昨日加权) ----
    zs_all = sorted(it[2] + it[3] for it in chosen)
    q1 = zs_all[len(zs_all) // 4]
    q2 = zs_all[len(zs_all) // 2]
    q3 = zs_all[3 * len(zs_all) // 4]

    def band(z):
        if z >= q2:
            return 'A 偏热'
        if z >= q1:
            return 'B 中偏热'
        if z >= q3:
            return 'C 中偏冷'
        return 'D 偏冷'

    labeled = [(band(it[2] + it[3]), it) for it in chosen]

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
    for i, (name, item) in enumerate(labeled, 1):
        fc, bc, fzs, bzs, yf, yb, _sc = item
        yst = []
        if yf:
            yst.append(fl + ','.join(
                f'{x:02d}' for x in sorted(set(fc) & last_f)))
        if yb:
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

    # ---- 覆盖度统计 (证明轮转覆盖生效) ----
    fc_cov = Counter(frozenset(t[0]) for t in tickets)
    bc_cov = Counter(frozenset(t[1]) for t in tickets)
    print(f'  ── 覆盖度 ──')
    print(f'    {fl} {len(fc_cov)}/{len(fcombs)} 种组合已覆盖: ' +
          ', '.join(f'{" ".join(f"{x:02d}" for x in sorted(k))}×{v}'
                    for k, v in sorted(fc_cov.items(),
                                       key=lambda kv: -kv[1])))
    print(f'    {bl} {len(bc_cov)}/{len(bcombs)} 种组合已覆盖: ' +
          ', '.join(f'{" ".join(f"{x:02d}" for x in sorted(k))}×{v}'
                    for k, v in sorted(bc_cov.items(),
                                       key=lambda kv: -kv[1])))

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
