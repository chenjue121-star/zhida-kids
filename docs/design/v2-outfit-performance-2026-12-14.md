# V2 衣橱与搭配性能复测

2026-12-14，基线为 `c38cd73` 的衣橱和搭配模块。使用本机 Python 3.13、内存 SQLite、模拟登录与合成衣物。未访问线上数据库、天气和模型服务。

## 结果

| 场景 | 改动前 | 改动后 |
| --- | ---: | ---: |
| 60 件衣物，按孩子查衣橱，取 1 件 | 185 次 SELECT | 9 次 SELECT |
| 60 件衣物，读取当天搭配上下文 | 201 次 SELECT | 23 次 SELECT |
| 48,400 种组合，纯规则计算中位数 | 468 ms | 222 ms |
| 规则计算期间 Python 跟踪到的峰值分配 | 13,673,344 B | 37,608 B |

SQL 次数覆盖完整 HTTP 请求，含用户与家庭权限校验。使用 SQLAlchemy 的 `before_cursor_execute` 事件计数。1 件衣物时，衣橱为 8 → 9 次，上下文为 24 → 23 次。衣橱分页多做一次计数，避免把整柜加载后再截取。搭配上下文按每 500 件一批加载使用关系和移除历史。

规则样例含 20 件上衣、20 件下装、10 件外套、10 双鞋。日常场景下外套和鞋可省略，组合数为 20 × 20 × 11 × 11。取 5 轮耗时的中位数，另跑一轮测内存。改动前规则和模型候选各排一次，改动后共享一份前 100 套候选。额外抽查 600 组随机衣橱与约束，无备用时前 100 套及顺序一致。

## 离线复现

在 V2 工作区的 `backend` 目录运行。第一条命令打印 SQL 次数，并检查筛选、候选顺序、备用丢失与版本变化、模型选中后的厚薄提示。第二条命令覆盖相关业务模块，本次共 159 项通过。

```sh
.venv/bin/python -B -m pytest -c pytest-v2.ini -p no:cacheprovider -q -s tests/v2/test_wardrobe_recommendation_regression.py
.venv/bin/python -B -m pytest -c pytest-v2.ini -p no:cacheprovider -q tests/v2/test_{wardrobe_recommendation_regression,b_history_filters,b_wardrobe_intake,b_operations,b_transaction_boundaries,b_worker_assets,c_rules,c_transactions,c_outfits,c_weather,d_acceptance,d_calendar,d_preferences,preferences,children,family_access}.py
```

在同一目录对比规则计算，基线从本地 Git 历史读入内存，工作区保持原样。

```sh
.venv/bin/python -B - <<'PY'
import subprocess, time, tracemalloc
from statistics import median
from types import ModuleType
from app.v2.outfits import rules

old = ModuleType('baseline')
exec(subprocess.check_output(['git', 'show', 'c38cd73:backend/app/v2/outfits/rules.py']), vars(old))
categories = ['top'] * 20 + ['bottom'] * 20 + ['outerwear'] * 10 + ['shoes'] * 10
items = [dict(id=str(i), garment_id=str(i), category=category, fit='fit', state='ready',
              thickness='medium', colors=['white'], pattern='solid') for i, category in enumerate(categories, 1)]
params = dict(scene='daily', age_months=20, weather=dict(status='known', temp_min=18, temp_max=23),
              comfort={}, styles={'clean_daily': 1})

def before():
    old.generate(items, **params)
    return old.options(items, **params)

def after():
    candidates = rules.options(items, **params)
    rules.generate(items, **params, candidates=candidates)
    return candidates

for run in (before, after):
    samples = []
    for _ in range(5):
        start = time.perf_counter()
        run()
        samples.append(time.perf_counter() - start)
    tracemalloc.start()
    run()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(run.__name__, round(median(samples) * 1000), 'ms', peak, 'B')
PY
```

## 适用范围与风险

- 本机规则耗时不含 HTTP、MySQL 锁等待、天气、模型、图片或真机渲染。内存数据只统计本次计算期间 Python 跟踪的分配。机器负载会影响结果。
- 仍需检查各个可行组合。相同样例换用局部备用时，明确指定第 2 件上衣替换第 20 件约 30 ms，省略替换位置约 583 ms。未指定时需逐套查找位置并验证兼容性。应保留客户端返回的 `replaces_garment_id`。整套备用（第 2、22 件）约 231 ms。
- 排序仍处于家庭事务内，多人同时修改时可能等待。移除历史筛选也需要读取各件最后一次移除的归属快照。未验证真实 MySQL 并发或超大衣橱的响应时间。
- 新规则版本 `d2` 使旧建议缓存失效。已选方案快照保留，切换版本前已核对但尚未保存的草稿可能需要重新核对。
