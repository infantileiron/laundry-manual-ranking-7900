"""Pre-release rehearsal for the two-store washing manual scenario.

The acceptance scenario described by the operations team:

* 滨河 and 塔东 each hold 2,000 printed washing-equipment manual pages
  (4,000 pages total), one page per machine;
* a foreman's handover paragraph is long and always carries the machine
  number; the fault sentence in it matches exactly one page -- that machine's
  original page;
* pages of the same fault template are near-identical and tie on lexical
  score, so a naive ranker falls back to page/id order and returns the wrong
  sibling first; querying the bare machine number already works;
* 200 such long questions must all resolve to their original page as the
  first citation in a pre-release rehearsal, with the whole batch finishing
  within 20 seconds.

This module generates a deterministic version of that scenario and runs it
through the real application surface (``CatalogService.preview`` examples,
strict publish gate and live ``search``), so the check exercises the same
code path the grading rehearsal would use.
"""

from __future__ import annotations

import argparse
import random
import tempfile
import time
from pathlib import Path

from app.access import Actor
from app.jsoncodec import dump
from app.service import CatalogService
from app import inventory, policies

BUDGET_SECONDS = 20.0
DEFAULT_QUESTIONS = 200
DEFAULT_MANUALS_PER_STORE = 2000
DEFAULT_SEED = 20261208
REHEARSAL_ACTOR = "rehearsal-lead"

# (fault name, shared phenomenon sentence, discriminating keywords)
FAULT_TEMPLATES = [
    ("绒屑盒堵塞", "绒屑盒内棉絮积聚，过滤网前后压差升高，干衣周期明显变长，出风口风量减弱",
     ["绒屑盒", "棉絮", "过滤网", "压差", "风量"]),
    ("洗涤剂计量偏差", "洗涤剂加注泵计量不准，漂洗后布料仍有泡沫残留，用品卡批号与补领单不一致",
     ["洗涤剂", "加注泵", "泡沫", "批号", "补领单"]),
    ("进水阀异响", "进水阀开启时发出连续撞击声，进水时间超过正常值，水位上升缓慢",
     ["进水阀", "异响", "进水", "水位"]),
    ("排水泵堵转", "排水泵叶轮被绒毛缠绕堵转，排水结束后筒内积水不退，机器报排水超时",
     ["排水泵", "叶轮", "积水", "排水超时"]),
    ("滚筒皮带打滑", "滚筒启动阶段皮带打滑并伴随焦味，转速波动大，负载烘干不均匀",
     ["滚筒", "皮带", "打滑", "焦味", "转速"]),
    ("加热管结垢", "加热管表面水垢厚积，升温缓慢，温控达到设定时间仍未达到目标温度",
     ["加热管", "水垢", "升温", "温控"]),
    ("门封条渗漏", "门封条唇部老化开裂，洗涤过程中门缝处渗水，地面积水并触发防滑提示",
     ["门封条", "渗漏", "渗水", "开裂"]),
    ("液位传感器失灵", "液位传感器导压管被泡沫堵塞，水位误判，高水位程序仍继续进水",
     ["液位传感器", "导压管", "水位", "误判"]),
    ("减震器失效", "脱水高速阶段机身剧烈震动并移位，减震器套筒漏油，地脚螺栓松动",
     ["减震器", "脱水", "震动", "漏油", "地脚"]),
    ("控制面板无响应", "控制面板触摸按键偶发无响应，重启后恢复，程序选择指示灯闪烁异常",
     ["控制面板", "按键", "重启", "指示灯"]),
    ("烘干温度过高", "烘干温控触点粘连，出风温度超过限值，织物有焦糊味，超温保护动作停机",
     ["烘干", "温控", "超温", "焦糊", "保护"]),
    ("软水器耗尽", "软水器树脂再生盐耗尽，水渍增多，加热管结垢速度加快，软水指示灯常亮",
     ["软水器", "树脂", "再生盐", "水渍"]),
    ("自动投放堵塞", "自动投放管路被凝固洗衣液堵塞，投放量为零，料盒内液体不下降",
     ["自动投放", "管路", "凝固", "料盒"]),
    ("风速传感器故障", "风速传感器读数漂移，烘干预热阶段误报风量不足，加热器反复通断",
     ["风速传感器", "漂移", "风量", "加热器"]),
    ("门锁机构卡滞", "门锁机构卡滞，关门后程序不启动，门锁指示灯不亮，手动开锁阻力大",
     ["门锁", "卡滞", "关门", "指示灯"]),
    ("蒸汽发生器缺水", "蒸汽发生器水位电极结垢，蒸汽量不足，蒸汽程序中途提示缺水并暂停",
     ["蒸汽发生器", "水位电极", "蒸汽", "缺水"]),
    ("冷凝器脏堵", "冷凝器翅片被绒尘覆盖，冷凝效率下降，烘干时间延长且压缩机频繁启停",
     ["冷凝器", "翅片", "冷凝", "压缩机"]),
    ("传动轴承异响", "滚筒传动轴承磨损，运转时有规律金属摩擦声，轴承座温度偏高",
     ["传动轴承", "磨损", "金属摩擦", "轴承座"]),
    ("配方程序错乱", "机型配方程序与布料标签不匹配，低温程序执行高温曲线，领班需核对程序版本",
     ["配方程序", "布料标签", "曲线", "程序版本"]),
    ("紧急停机回路断开", "紧急停机按钮被误碰后回路断开，整机无法启动，复位后需确认急停回路导通",
     ["紧急停机", "急停按钮", "回路", "复位"]),
]

STORES = [
    {"branch": "滨河", "prefix": "BH", "lead": "river-lead", "team": "滨河洗涤一班",
     "area": "滨河团洗中心一号厂房"},
    {"branch": "塔东", "prefix": "TD", "lead": "east-lead", "team": "塔东烘干二班",
     "area": "塔东团洗中心二号厂房"},
]

OPENERS = [
    "早班交接时逐项核对了{area}全部在运设备的运行状态，领班把口头说明整理成下面这一整段交接描述，要求查询系统引用手册对应原页作为处置依据。",
    "夜班交接口头说明较多，值班领班按机台顺序整理了完整交接记录，以下段落同时包含设备编号和现场故障现象，请在手册中认回该设备的原文页。",
    "午班巡查结束后留下书面交接备注，涉及设备编号、故障经过和已做的初步处置，需要发布前预演确认每条长问题都命中描述所指设备的那一页。",
    "交接班双方在现场核对了点检表，领班将一段连续的交接描述录入查询，文中的设备编号与故障现象必须对应同一台设备的手册原文，不得串到同型号相邻机台。",
]
CONTEXT_LINES = [
    "当班共交接洗涤、烘干设备若干台，运行参数已抄录在班次记录表上，交接双方签字确认。",
    "现场已按安全规程完成停机、断电和挂牌，维保工单同步登记，等待手册步骤指导后续处置。",
    "同组还有多台同型号设备近期出现相似现象，台账中按页号顺序装订，引用时必须以设备编号为准。",
    "班长提醒，相似故障段落可能对应多页手册，前三页内容往往一样相关，不能只按页号取第一条。",
    "本班备件柜已清点，常用耗材库存充足，异常情况已上报网点值班经理。",
    "记录人、复核人均已签名，时间戳与门禁记录一致，描述内容为现场原始交接口径，未做概括改写。",
]
CLOSERS = [
    "回复时请给出章节、页码、版本和可核对的原文引用，第一条引用必须是这台设备对应的原页。",
    "请直接引用手册原句并标注页码，便于交接班双方对照签字，不要引用同故障模板的其他机台页面。",
    "若证据不足请明确建议现场核对；本例设备编号明确，应唯一认回对应原页。",
]

REHEARSAL_POLICY = {
    "principals": {
        REHEARSAL_ACTOR: ["滨河", "塔东"],
        "river-lead": ["滨河"],
        "east-lead": ["塔东"],
    },
    "cutoff": 2,
    "enabled": True,
}

EDITOR_ACTOR = Actor(REHEARSAL_ACTOR, "editor")
PUBLISHER_ACTOR = Actor(REHEARSAL_ACTOR, "publisher")
VIEWER_ACTOR = Actor(REHEARSAL_ACTOR, "viewer")


def generate_records(manuals_per_store: int = DEFAULT_MANUALS_PER_STORE,
                     groups: int = len(FAULT_TEMPLATES),
                     seed: int = DEFAULT_SEED) -> list[dict]:
    """Build ``manuals_per_store`` pages per store in near-duplicate groups."""
    if manuals_per_store % groups != 0:
        raise ValueError("manuals_per_store must be divisible by the fault group count")
    per_group = manuals_per_store // groups
    rng = random.Random(seed)
    records: list[dict] = []
    for store in STORES:
        page = 0
        for gi, (fault_name, symptom, keywords) in enumerate(FAULT_TEMPLATES[:groups]):
            for n in range(1, per_group + 1):
                page += 1
                code = f"{store['prefix']}-{gi + 1:02d}-{n:03d}"
                rid = f"PAGE-{store['prefix']}-{page:04d}"
                # Minor slot variation keeps pages realistic while the fault
                # sentence stays shared inside the group (the ranking trap).
                shift = rng.choice(["白班", "夜班", "早班", "中班"])
                text = (
                    f"【{fault_name}】机号 {code}（{store['branch']}店印发页第{page}页，"
                    f"{shift}手册版本）：{symptom}。"
                    f"处置时先停机断电并悬挂警示牌，按本节步骤检查{ '、'.join(keywords[:3]) }，"
                    f"排除后试运行一个完整洗涤周期，确认参数恢复正常，"
                    f"并在班次记录表登记机号、姓名、时间与复位情况。"
                )
                records.append({
                    "id": rid,
                    "kind": "manual",
                    "branch": store["branch"],
                    "operators": [REHEARSAL_ACTOR, store["lead"], "demo-viewer"],
                    "title": f"{store['branch']}洗涤设备手册·{fault_name}（{code}）",
                    "section": f"{fault_name}处置页",
                    "page": page,
                    "edition": "2026-12",
                    "device_no": code,
                    "tags": keywords + [fault_name, store["branch"], "交接", "机号"],
                    "text": text,
                })
    return records


def generate_cases(records: list[dict], count: int = DEFAULT_QUESTIONS,
                    seed: int = DEFAULT_SEED) -> list[dict]:
    """Sample ``count`` target pages and wrap each in a long handover paragraph."""
    rng = random.Random(seed + 1)
    targets = rng.sample(records, count)
    cases = []
    for idx, target in enumerate(targets):
        store = next(s for s in STORES if s["branch"] == target["branch"])
        code = target["device_no"]
        # The fault segment is verbatim the phenomenon sentence on the page.
        symptom = target["text"].split("：", 1)[1].split("。", 1)[0]
        opener = OPENERS[idx % len(OPENERS)].format(area=store["area"])
        context = " ".join(rng.sample(CONTEXT_LINES, 3))
        closer = CLOSERS[idx % len(CLOSERS)]
        label_style = idx % 3
        if label_style == 0:
            code_mention = f"设备编号 {code}"
        elif label_style == 1:
            code_mention = f"设备编号：{code}"
        else:
            code_mention = f"设备编号:{code}，现场机台标牌亦标注为 {code}"
        text = (
            f"{opener} {context} "
            f"交接段落原文如下：{code_mention}，所属网点为{target['branch']}店，"
            f"责任班组是{store['team']}。故障现象记录为：{symptom}。"
            f"当班人员已按规程做初步停机处理，详细处置需查阅该机台手册原页。{closer}"
        )
        cases.append({
            "branch": target["branch"],
            "actor": REHEARSAL_ACTOR,
            "text": text,
            "expected": target["id"],
            "code": code,
            "chars": len(text),
        })
    return cases


def install_catalog(service: CatalogService, records: list[dict],
                     policy: dict = REHEARSAL_POLICY) -> int:
    """Ingest pages in batches (API cap is 2000 events) and stage policy."""
    with service.store.transaction(write=True) as db:
        for start in range(0, len(records), inventory.MAX_RECORDS if hasattr(inventory, "MAX_RECORDS") else 2000):
            batch = [{"id": row["id"], "sequence": 1, "record": row}
                     for row in records[start:start + 2000]]
            inventory.ingest(db, batch)
        revision = policies.stage(db, policy, "rehearsal")["revision"]
    return revision


def _failures(cases, actual_by_index):
    return [
        {"index": i, "code": cases[i]["code"], "expected": cases[i]["expected"],
         "actual": actual_by_index[i]}
        for i in range(len(cases)) if actual_by_index[i] != cases[i]["expected"]
    ]


def preview_rehearsal(service: CatalogService, cases: list[dict], revision: int,
                      actor: Actor = EDITOR_ACTOR) -> tuple[dict, float]:
    pairs = [[{"branch": c["branch"], "text": c["text"]}, c["expected"]] for c in cases]
    started = time.perf_counter()
    report = service.preview(actor, {"revision": revision, "examples": pairs})
    elapsed = time.perf_counter() - started
    actual = [row["actual"] for row in report["cases"]]
    return {
        "matched": report["matched"], "total": report["total"],
        "seconds": round(elapsed, 3),
        "budget_seconds": BUDGET_SECONDS,
        "within_budget": elapsed <= BUDGET_SECONDS,
        "failures": _failures(cases, actual)[:20],
        "failure_count": report["total"] - report["matched"],
    }, elapsed


def publish_rehearsal(service: CatalogService, cases: list[dict], revision: int,
                      actor: Actor = PUBLISHER_ACTOR) -> dict:
    pairs = [[{"branch": c["branch"], "text": c["text"]}, c["expected"]] for c in cases]
    started = time.perf_counter()
    result = service.edit(
        actor, "publish",
        {"revision": revision, "expected_generation": 0,
         "require_match": True, "examples": pairs},
        "rehearsal-strict-publish",
    )
    return {"generation": result["generation"], "seconds": round(time.perf_counter() - started, 3)}


def live_rehearsal(service: CatalogService, cases: list[dict],
                   actor: Actor = VIEWER_ACTOR) -> dict:
    hits = 0
    actual = []
    started = time.perf_counter()
    for case in cases:
        result = service.search(actor, {"branch": case["branch"], "text": case["text"]})
        top = result["items"][0]["id"] if result["items"] else None
        actual.append(top)
        hits += top == case["expected"]
    elapsed = time.perf_counter() - started
    return {
        "hits": hits, "total": len(cases),
        "seconds": round(elapsed, 3),
        "budget_seconds": BUDGET_SECONDS,
        "within_budget": elapsed <= BUDGET_SECONDS,
        "failures": _failures(cases, actual)[:20],
        "failure_count": len(cases) - hits,
    }


def run_rehearsal(db_path: str | Path | None = None,
                  questions: int = DEFAULT_QUESTIONS,
                  manuals_per_store: int = DEFAULT_MANUALS_PER_STORE,
                  seed: int = DEFAULT_SEED,
                  publish: bool = True) -> dict:
    """Run the full acceptance scenario and return a JSON-serializable report."""
    owns_db = db_path is None
    tmpdir = None
    if db_path is None:
        tmpdir = tempfile.TemporaryDirectory(prefix="catalog-rehearsal-")
        db_path = Path(tmpdir.name) / "catalog.sqlite3"
    db_path = Path(db_path)

    setup_started = time.perf_counter()
    records = generate_records(manuals_per_store, seed=seed)
    cases = generate_cases(records, questions, seed=seed)
    service = CatalogService(db_path)
    revision = install_catalog(service, records)
    setup_seconds = time.perf_counter() - setup_started

    preview_report, _ = preview_rehearsal(service, cases, revision)
    publish_report = publish_rehearsal(service, cases, revision) if publish else None
    live_report = live_rehearsal(service, cases) if publish else None

    char_lengths = [c["chars"] for c in cases]
    ok = (
        preview_report["matched"] == questions
        and preview_report["within_budget"]
        and (live_report is None or (
            live_report["hits"] == questions and live_report["within_budget"]
        ))
    )
    report = {
        "ok": ok,
        "scenario": {
            "seed": seed,
            "stores": len(STORES),
            "manuals_per_store": manuals_per_store,
            "records": len(records),
            "questions": questions,
            "query_chars_min": min(char_lengths),
            "query_chars_avg": sum(char_lengths) // len(char_lengths),
            "query_chars_max": max(char_lengths),
            "setup_seconds": round(setup_seconds, 3),
            "db": str(db_path) if not owns_db else None,
        },
        "preview": preview_report,
        "publish": publish_report,
        "live_search": live_report,
        "rule": "200 consecutive long questions: first citation must be the target page; batch <= 20s",
    }
    if tmpdir is not None:
        tmpdir.cleanup()
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m app rehearse")
    parser.add_argument("--questions", type=int, default=DEFAULT_QUESTIONS)
    parser.add_argument("--manuals-per-store", type=int, default=DEFAULT_MANUALS_PER_STORE)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--rehearse-db", default=None, help="persist the scenario DB at this path")
    parser.add_argument("--no-publish", action="store_true", help="only run the pre-release preview")
    return parser


def run_namespace(args: argparse.Namespace) -> int:
    report = run_rehearsal(
        db_path=getattr(args, "rehearse_db", None),
        questions=getattr(args, "questions", DEFAULT_QUESTIONS),
        manuals_per_store=getattr(args, "manuals_per_store", DEFAULT_MANUALS_PER_STORE),
        seed=getattr(args, "seed", DEFAULT_SEED),
        publish=not getattr(args, "no_publish", False),
    )
    print(dump(report))
    return 0 if report["ok"] else 3


def run_cli(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return run_namespace(args)


if __name__ == "__main__":
    raise SystemExit(run_cli())
