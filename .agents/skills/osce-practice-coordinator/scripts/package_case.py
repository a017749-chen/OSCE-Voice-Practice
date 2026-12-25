"""Validate an OSCE practice case and export self-contained voice/text files.

Requires PyYAML and jsonschema. No model, network or overwrite operations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import zipfile
import tempfile
from datetime import date
from pathlib import Path

import jsonschema
import yaml

SKILL = Path(__file__).resolve().parents[1]
SKILLS = SKILL.parent

DEFAULT_BASELINE_FACT_COVERAGE = {
    "history": {
        "past_history": ["既往", "過去病史", "慢性病", "手術", "住院", "生過大病"],
        "medication": ["藥物", "用藥", "吃藥", "保健品", "止痛藥"],
        "allergy": ["過敏"],
        "social_lifestyle": ["菸", "抽菸", "喝酒", "啤酒", "飲酒", "工作", "職業", "飲食"],
        "family_history": ["家族", "家人", "父親", "母親", "爸爸", "媽媽", "父母"],
        "patient_perspective": ["擔心", "擔憂", "想法", "期待", "以為", "顧慮"],
    },
    "communication": {
        "prior_understanding": ["理解", "想法", "以為", "看法", "認知"],
        "concerns_emotion": ["擔憂", "擔心", "怕", "焦慮", "顧慮"],
        "life_context": ["工作", "生活", "夜班", "家庭", "日常", "障礙", "飲食"],
        "past_history_medication": ["既往", "過去病史", "病史", "慢性病", "藥物", "用藥", "吃藥"],
        "allergy": ["過敏"],
    },
    "explanation": {
        "prior_understanding": ["理解", "想法", "猜測", "以為", "期待", "看法"],
        "concerns_life_context": ["擔憂", "擔心", "怕", "顧慮", "工作", "請假", "家庭", "生活", "帶班"],
        "past_history_medication": ["既往", "過去病史", "病史", "大病", "慢性病", "藥物", "用藥", "吃藥", "進食", "吃東西"],
        "allergy": ["過敏"],
    },
}


def blueprint(kind, n, rules):
    """Calculate limits and a starting allocation without inventing a clinical case."""
    conf = rules["checklist"]
    if not conf["items_min"] <= n <= conf["items_max"]:
        raise ValueError(f"Use {conf['items_min']}–{conf['items_max']} checklist items")
    sections = {
        "history": ["開場", "時序與症狀特徵", "鑑別線索及警訊", "背景與危險因子", "病人觀點與摘要"],
        "communication": ["開場", "理解與擔憂", "白話衛教與協商", "回述及澄清", "摘要與追蹤"],
        "explanation": ["開場", "理解與擔憂", "檢查解釋、選項與安全", "回述及澄清", "決策與銜接"],
    }
    hx = kind == "history"
    limit = math.floor(n*rules["station_types"]["history"]["lqqopera_max_fraction"]) if hx else 0
    counts = [1, min(3, limit), 0, 3 if n>=12 else 2, 2] if hx else [1, 3 if n>=13 else 2, 0, 1, 2]
    counts[2] = n - sum(counts)
    return {"station_type": kind, "minutes": rules["station"]["minutes"], "items": n,
            "max_score": 2*n, "main_min": math.ceil(n*conf["main_construct_min_fraction"]),
            "star_range": [conf["high_discrimination_min"], conf["high_discrimination_max"]],
            "generic_max": conf["generic_items_max"], "sub_items_max": conf["sub_items_max"],
            "lqqopera_max": limit, "suggested_allocation": dict(zip(sections[kind], counts))}


def native_station(case):
    station = {k: case[k] for k in ("station_type", "number", "sign", "candidate", "examiner", "sp")}
    if case["schema_version"] == "1.1":
        sp = dict(station["sp"])
        sp["principles"] = "開場白「" + case["patient"]["opening"] + "」\n" + sp["principles"]
        sp["principles"] += "\n未設定的資訊不可假設正常或陰性。只回答已被問到的部分。"
        sp["principles"] += "".join("\n" + q["id"]+"　"+q["trigger"]+"　"+q["text"] for q in case["active_questions"])
        sp["principles"] += "\n" + case["patient"]["emotion_rules"] + "\n" + case["patient"]["unknown_response"]
        sp["principles"] += "\n固定事實（依詢問範圍分段揭露）\n" + "\n".join(
            f"{f['id']}　{f['trigger']} → {f['response']}" for f in case["facts"])
        station["sp"] = sp
    return {**station, "rubric": "checklist", "checklist": case["rubric"]["items"]}


def clean(value):
    return "".join(value.split()).casefold()


def check_links(case, rules, errors):
    items = case["rubric"]["items"]
    cand, design = case["candidate"], case["design"]
    strict = case["schema_version"] == "1.1"
    for field, values in (("tasks", cand["tasks"]), ("competencies", design["competencies"]),
                          ("differentials", case["examiner"]["differentials"]),
                          ("item text", [i["text"] for i in items]),
                          ("global anchors", case["rubric"]["global_anchors"].values()),
                          ("question text", [q["text"] for q in case["active_questions"]])):
        if len(set(map(clean, values))) != len(values):
            errors.append(f"Duplicate {field}")
    for key, values in (("task", cand["tasks"]), ("competency", design["competencies"])):
        used = {i[key] for i in items if key in i}
        if used and max(used) > len(values):
            errors.append(f"Unknown {key} number")
        if strict and used != set(range(1, len(values)+1)):
            errors.append(f"Every {key} must be scored at least once")
    for item in items:
        parts = item.get("sub_items", [])
        if len(parts) > rules["checklist"]["sub_items_max"] or len(set(map(clean, parts))) != len(parts):
            errors.append(f"{item['id']}: too many or duplicate sub_items")
        if len(set(map(clean, item["anchors"].values()))) != 3:
            errors.append(f"{item['id']}: duplicate anchors")
    for source in case["sources"]:
        try:
            date.fromisoformat(source["checked"])
        except ValueError:
            errors.append(f"{source['id']}: invalid review date")
    if strict:
        allowed = {"vitals", "symptoms", "history", "medications", "other", "other_2"}
        if set(cand["report"]) - allowed or not all(v.strip() for v in cand["report"].values()):
            errors.append("Use nonempty report fields supported by the Word template")
        if not re.search(r"(?<!\d)(?:10|[0-9])\s*/\s*10(?!\d)", case["sp"]["emotion"]):
            errors.append("SP emotion needs a 0–10 rating written as x/10")
        if re.search(r"★|評分錨點|標準答案|(?<![a-zA-Z0-9])[HCEQF]\d{2}(?![a-zA-Z0-9])", case["sign"]+" "+json.dumps(cand, ensure_ascii=False)):
            errors.append("Remove scoring keys and hidden references from the candidate view")
    questions = case["active_questions"]
    prompted = {x for q in questions for x in q["item_ids"]}
    if prompted != {i["id"] for i in items if i["sp_prompted"]}:
        errors.append("sp_prompted must exactly match the items linked to active questions")
    for q in questions:
        if re.fullmatch(r"(?:考生)?(?:停頓|沉默|適當時機|已說明|回答之後|說明後)[時後。]*", clean(q["trigger"])):
            errors.append(f"{q['id']}: need an observable trigger")
    rows = case["sp"]["dialogue"]
    for row in rows:
        if row.get("question") or re.search(r"[?？]", row["sp"]):
            if not row.get("question") or not any(clean(row["sp"]) == clean(q["text"]) for q in questions):
                errors.append(f"{row['frame']}: mark and register the SP question in active_questions")
    if strict:
        for q in questions:
            if q["item_ids"] and not any(r.get("question") and clean(r["sp"]) == clean(q["text"]) for r in rows):
                errors.append(f"{q['id']}: scoring question needs a matching dialogue row")
    if rules["station_types"][case["station_type"]].get("teach_back_required"):
        marker = re.compile(r"teach[- ]?back|回述|回說|複述", re.I)
        dialogue = [r for r in rows if marker.search(r["frame"])]
        if not any(marker.search(i["text"]) for i in items):
            errors.append("Teach-back needs a scored item")
        if len({clean(r["sp"]) for r in dialogue}) < 2 or not any(
                re.search("澄清|修正|更正|再確認", r["frame"]) for r in dialogue[1:]):
            errors.append("Teach-back needs distinct initial and corrected dialogue rows")
        if not re.search("澄清|修正|更正", case["patient"]["teach_back"]):
            errors.append("Specify when SP corrects the fixed misunderstanding")


def validate_case(case, rules):
    schema = json.loads((SKILL / "references/case.schema.json").read_text(encoding="utf-8"))
    errors = [f"{'/'.join(map(str, e.absolute_path))}: {e.message}"
              for e in jsonschema.Draft202012Validator(schema).iter_errors(case)]
    if errors:
        raise ValueError("Schema validation failed:\n" + "\n".join(errors))
    items, facts = case["rubric"]["items"], case["facts"]
    check_links(case, rules, errors)
    n, conf = len(items), rules["checklist"]
    fact_ids = [f["id"] for f in facts]
    item_ids = [i["id"] for i in items]
    if len(fact_ids) != len(set(fact_ids)) or len(item_ids) != len(set(item_ids)):
        errors.append("Duplicate fact/item ID")
    if len({q["id"] for q in case["active_questions"]}) != len(case["active_questions"]):
        errors.append("Duplicate active-question ID")
    for item in items:
        if set(item["fact_ids"]) - set(fact_ids):
            errors.append(f"{item['id']}: unknown fact IDs")
    if not conf["items_min"] <= n <= conf["items_max"]:
        errors.append("Checklist item count outside canonical rules")
    if case["rubric"]["max_score"] != 2 * n:
        errors.append("max_score must equal 2*N")
    stars = sum(i["star"] for i in items)
    if not conf["high_discrimination_min"] <= stars <= conf["high_discrimination_max"]:
        errors.append("Star-item count outside canonical rules")
    if sum(i["generic"] for i in items) > conf["generic_items_max"]:
        errors.append("Too many generic items")
    if sum(i["main_construct"] for i in items) < math.ceil(n * conf["main_construct_min_fraction"]):
        errors.append("Too few main-construct items")
    if case["station_type"] == "history":
        limit = math.floor(n * rules["station_types"]["history"]["lqqopera_max_fraction"])
        if sum(i["lqqopera"] for i in items) > limit:
            errors.append("Too many LQQOPERA groups")
    elif any(i["lqqopera"] for i in items):
        errors.append("LQQOPERA marker only applies to history stations")
    questions = case["active_questions"]
    if len(questions) > rules["sp"]["questions_max"]:
        errors.append("Too many active SP questions")
    if sum(bool(q["item_ids"]) for q in questions) > rules["sp"]["scoring_questions_max"]:
        errors.append("Too many scoring-related active SP questions")
    for question in questions:
        for item_id in question["item_ids"]:
            if item_id not in item_ids:
                errors.append(f"{question['id']}: unknown item {item_id}")
            elif not next(i for i in items if i["id"] == item_id)["sp_prompted"]:
                errors.append(f"{item_id}: missing sp_prompted marker")
    for key, text in (("sign_patient_info_chars", case["sign"]),
                      ("candidate_background_chars", case["candidate"]["background"])):
        if len(text) > rules["limits"][key]:
            errors.append(f"{key} exceeded")
    if len(case["candidate"]["tasks"]) > rules["limits"]["candidate_tasks_max"]:
        errors.append("Too many candidate tasks")
    if len(case["examiner"]["differentials"]) < rules["limits"]["differentials_min"]:
        errors.append("Too few differentials/care contexts")
    if sum(row.get("question", False) for row in case["sp"]["dialogue"]) > rules["sp"]["dialogue_question_rows_max"]:
        errors.append("Too many SP dialogue question rows")
    fact_corpus = "\n".join(f"{f['trigger']} {f['response']}" for f in facts)
    coverage = rules.get("baseline_fact_coverage", DEFAULT_BASELINE_FACT_COVERAGE).get(case["station_type"], {})
    for category, keywords in coverage.items():
        if not any(kw in fact_corpus for kw in keywords):
            errors.append(f"Missing baseline fact coverage ({case['station_type']}.{category})")
    if errors:
        raise ValueError("Case validation failed:\n" + "\n".join(errors))


def runtime_text(rules):
    sp = (SKILLS / "osce-standardized-patient/assets/runtime-instructions.txt").read_text(encoding="utf-8")
    fb = (SKILLS / "osce-practice-feedback/assets/feedback-instructions.txt").read_text(encoding="utf-8")
    return (sp + "\n\n" + fb + "\n\n【本站使用的規則數值】\n" +
            f"時間 {rules['station']['minutes']} 分鐘（由外部計時）；劇本 SP 提問後相應項目最高 "
            f"{rules['sp']['prompted_item_score_cap']} 分。\n")


# Student-facing labels for candidate.report keys. "other", "other_2", ... carry their own
# description in the value (e.g. "腹部電腦斷層：…"), so they are listed without a label.
REPORT_LABELS = {"vitals": "生命徵象", "symptoms": "主要症狀", "history": "過去病史", "medications": "藥物史"}


def report_line(key, value):
    label = REPORT_LABELS.get(key)
    return f"- {label}：{value}" if label else f"- {value}"


def candidate_text(case, rules):
    cand = case["candidate"]
    data = cand["report"]
    report = "\n".join(report_line(key, data.get(key, "須由考生自行詢問"))
                       for key in dict.fromkeys([*REPORT_LABELS, *data]))
    return (f"# {case['station_id']} 考生指引\n\n"
            f"版本：{case['case_version']}｜虛構教學情境｜對象：{case['learner']}\n\n"
            f"背景：{cand['background']}\n\n任務：\n" +
            "\n".join(f"- ● {task}" for task in cand["tasks"]) +
            f"\n\n時間：{rules['station']['minutes']} 分鐘，請使用外部計時器。\n\n" +
            "\n".join(f"- {note}" for note in cand["notes"]) +
            f"\n\n可取得資料：{cand['available_data']}\n\n{report}\n")


def row(*cells):
    return "| " + " | ".join(str(x).replace("|", "&#124;").replace("\n", "<br>") for x in cells) + " |"


PRACTICE_PROMPTS = [
    "核對站次、版本、考生任務和可提供資料。",
    "與 SP 核對開場、揭露時機和禁止提示的內容。",
    "依相同的時間與條件施測，記錄實際發生的提示。",
    "逐項比對錨點。缺段記 NA，只報可評小計，不推算全站分數。",
    "另評整體表現，結束後用對話證據說明優點和下一次重練目標。"
]


def lesson_text(case, rules):
    rubric, design, examiner, sp = (case[k] for k in ("rubric", "design", "examiner", "sp"))
    items, n = rubric["items"], len(rubric["items"])
    kind = case["station_type"]
    label = {"history": "病史詢問", "communication": "醫病溝通與衛教", "explanation": "病情解釋及臨床處置"}[kind]
    cap = rules["sp"]["prompted_item_score_cap"]
    lines = [f"# {case['title']}｜教師用完整教案", "",
             f"{case['station_id']}　版本 {case['case_version']}　虛構病例，供形成性練習", "",
             "## 藍圖與能力對齊", "",
             f"{case['learner']}｜{label}｜{examiner['setting']}｜難度 {design.get('difficulty','待評')}",
             f"限時 {rules['station']['minutes']} 分鐘，共 {n} 項，滿分 {2*n} 分。", "",
             "配分核對　" + "｜".join(f"{label} {sum(i[key] for i in items)} 項" for key,label in
                  (("star","★"),("generic","共通"),("main_construct","主要能力"),("lqqopera","LQQOPERA"))), "",
             design["objective"], "", design["core_task"], "",
             *[f"- 能力 {k}　{v}" for k,v in enumerate(design["competencies"],1)],
             "", *["- "+d for d in design["decisions"]], "",
             "## 一、告示牌", "", f"第 {case['number']} 站", "", case["sign"], "",
             "## 二、考生指引", "", candidate_text(case,rules).split("\n\n",1)[1],
             "## 三、評分表", "",
             f"考生編號 __________　站型 {label}　難度 □極難 □難 □中 □易", "",
             f"滿分 {2*n} 分　總得分 ______ 分　考官簽名 __________", "",
             "★ 為預期具鑑別力的項目，尚待實測。每列勾選一格。缺少觀察證據時在註解記 NA。", "",
             row(f"評分項目（共 {n} 項）","0 沒有做到","1 部分做到","2 完全做到","註解"), "|---|---|---|---|---|"]
    for i in items:
        lines.append(row(i["id"]+" "+("★" if i["star"] else "")+i["text"], "□", "□", "□", ""))
    lines += ["", "整體表現另評，不加進條列總分。", ""]
    lines += [f"- □ {k} 分 {name}　{rubric['global_anchors'][str(k)]}"
              for k,name in enumerate(("差","待加強","普通","良好","優秀"),1)]
    lines += ["", "## 四、考官指引", "", "### 形成性練習的五項考官任務", "",
              *[f"{n}. {v}" for n,v in enumerate(PRACTICE_PROMPTS,1)], "",
              "場景與人員　"+examiner["setting"]+"，"+examiner["sp_profile"],
              "", "起始姿勢　"+examiner["start_position"], "", "道具　"+examiner["props"], "",
              examiner["summary"], "", "### 鑑別診斷或照護脈絡", "",
              *[f"{k}. {v}" for k,v in enumerate(examiner["differentials"],1)],
              "", "### 逐項評分說明", "",
              "任務與能力依考生指引和藍圖的列出順序編號。純語音只評可聽見的行為。", "",
              row("項目與子行為","任務／能力","0 分","1 分","2 分","SP 事實與提示限制"), "|---|---|---|---|---|---|"]
    for i in items:
        link = f"{i['task']}／{i['competency']}" if "task" in i and "competency" in i else "舊版待核"
        ids = "、".join(q["id"] for q in case["active_questions"] if i["id"] in q["item_ids"])
        note = f"。經 SP {ids} 提問後才說明者，最多給 {cap} 分。已主動完成者不降分。" if ids else ""
        lines.append(row(i["id"]+" "+"、".join(i.get("sub_items",[i["text"]])),link,
                         *(i["anchors"][k] for k in "012"), "、".join(i["fact_ids"])+note))
    third = "SP 的回應" if kind=="history" else "SP 的回應或提問"
    lines += ["", "SP 劇本摘要　"+sp["summary"], "", "## 五、SP 指引（劇本）", "",
              *["- "+v for v in (case["patient"]["identity"], sp["setting"], examiner["props"],
                sp["start_position"],sp["emotion"],sp["manner"],sp["voice"],sp["summary"],
                "開場白　"+case["patient"]["opening"],sp["principles"],case["patient"]["emotion_rules"],
                case["patient"]["teach_back"],"未知資訊　"+case["patient"]["unknown_response"])],
              "", row("事實 ID","觸發條件","固定回應內容"),"|---|---|---|"]
    lines += [row(f["id"],f["trigger"],f["response"]) for f in case["facts"]]
    lines += ["", row("病歷架構","醫師對 SP 說的話",third), "|---|---|---|"]
    lines += [row(d["frame"],d["candidate"],d["sp"]) for d in sp["dialogue"]]
    lines += ["", "### 主動提問", ""]
    lines += [f"- {q['id']}　{q['trigger']}　「{q['text']}」　對應項目 {'、'.join(q['item_ids']) or '無'}" for q in case["active_questions"]] or ["無。由考生引導。"]
    lines += ["", "### 診間示意圖", "", sp["room_diagram"], "", "### 來源與限制", "",
              "身分與病例數值為虛構。教學前請教師覆核內容、評分及時間可行性。", ""]
    lines += [f"- [{s['id']}]({s['url']})　{s['use']}（{s['checked']}）" for s in case["sources"]]
    lines += ["", "原病例的驗證註記", "", *[f"- {k}　{v}" for k,v in case["validation"].items()]]
    return "\n".join(lines)+"\n"


def clean_word(word, prompts):
    """Keep template styles but remove template author information and adapt examiner wording."""
    from docx import Document
    from lxml import etree as ElementTree
    doc = Document(word)
    paragraphs = doc.paragraphs
    first = next(k for k,p in enumerate(paragraphs) if p.text.strip()=="考官任務提示")
    for n, prompt in enumerate(prompts,1):
        p = paragraphs[first+n]
        if not p.text.startswith(f"{n}."):
            raise ValueError("Check examiner prompt layout in the selected Word engine")
        p.runs[0].text = f"{n}. {prompt}"
        for run in p.runs[1:]:
            run.text = ""
    from docx.oxml import OxmlElement
    from docx.shared import Pt
    # Place breaks on headings rather than on empty paragraphs that can overflow.
    for i,p in enumerate(paragraphs):
        if p._p.xpath('.//w:br[@w:type="page"]') and not p.text.strip():
            paragraphs[i+1].paragraph_format.page_break_before = True
            p._p.getparent().remove(p._p)
        if p.text in ("診間示意圖","劇本對白例句","評分說明","病情摘要","SP 劇本摘要","劇情摘要","考官任務提示"):
            p.paragraph_format.keep_with_next = True
        if p.text.strip().startswith(("完全做到：","部分做到：")):
            p.paragraph_format.keep_with_next = True
            paragraphs[i-1].paragraph_format.keep_with_next = True
        if p.text.strip().startswith("※ 經 SP"):
            paragraphs[i-1].paragraph_format.keep_with_next = True
    for p in doc.paragraphs:
        if "\n固定事實（依詢問範圍分段揭露）\n" in p.text:
            summary, facts = p.text.split("\n固定事實（依詢問範圍分段揭露）\n",1)
            p.text = summary
            p.runs[0].font.size = Pt(12)
            pos = p._p
            for line in ["固定事實（依詢問範圍分段揭露）", *facts.splitlines()]:
                para = doc.add_paragraph()
                run = para.add_run(line)
                run.font.size = Pt(12)
                run.bold = line.startswith("固定事實")
                para.paragraph_format.keep_together = True
                para.paragraph_format.keep_with_next = run.bold
                para.paragraph_format.space_after = Pt(3)
                pos.addnext(para._p)
                pos = para._p
    for table in doc.tables:
        for r in table.rows:
            r._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        if len(table.columns) in (3,5):
            table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        if len(table.columns)==2 and len(table.rows)==3:
            for r in table.rows[:-1]:
                for cell in r.cells:
                    for p in cell.paragraphs:
                        p.paragraph_format.keep_with_next = True
    doc.save(word)
    cleaned = word.with_name("practice.docx")
    with zipfile.ZipFile(word) as source, zipfile.ZipFile(cleaned,"w") as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename in ("docProps/core.xml","docProps/app.xml"):
                xml = ElementTree.fromstring(data)
                for field in list(xml):
                    if field.tag.split("}")[-1] in ("creator","lastModifiedBy","Company","Manager","title","subject","description","keywords"):
                        xml.remove(field)
                data = ElementTree.tostring(xml,encoding="UTF-8",xml_declaration=True,standalone=True)
            target.writestr(info,data)
    cleaned.replace(word)


def build_word(engine, station_yaml):
    """Use only the explicitly selected local authoring engine, before publishing any output."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source, word = folder / "station.yaml", folder / "station.docx"
        source.write_text(station_yaml, encoding="utf8")
        for name, args in (("build_station", [source, "-o", word]), ("validate_station", [word])):
            result = subprocess.run([sys.executable,"-B","-X","utf8",engine/"scripts"/(name+".py"),*args],
                                    capture_output=True, text=True, encoding="utf8")
            if name == "build_station" and not result.returncode:
                clean_word(word, PRACTICE_PROMPTS)
            if result.returncode:
                raise ValueError(f"{name} failed\n{result.stdout}\n{result.stderr}")
        return word.read_bytes(), result.stdout + "\n尚待逐頁目視與教師審閱。\n"


def export_case(case_path, rules_path, output, engine=None):
    case = json.loads(Path(case_path).read_text(encoding="utf-8"))
    rules = yaml.safe_load(Path(rules_path).read_text(encoding="utf-8"))
    validate_case(case, rules)
    prompt = runtime_text(rules)
    candidate = candidate_text(case, rules)
    packet = ("OSCE 語音演練包\n" + f"站次 {case['station_id']}／版本 {case['case_version']}\n"
              "本檔包含延後揭露的教學答案，持有人可閱讀。只用於虛構病例練習。\n\n" + prompt +
              "\n【考生可見指引】\n" + candidate + "\n【病例資料 JSON 僅依規則使用，結束前不要完整朗讀】\n" +
              json.dumps(case, ensure_ascii=False, indent=2) + "\n")
    payload = {"考生指引.md": candidate, "完整教案.md": lesson_text(case, rules),
               "語音演練包.txt": packet, "教案內容.yaml": yaml.safe_dump(native_station(case), allow_unicode=True, sort_keys=False)}
    if engine:
        engine = Path(engine).resolve()
        canonical = yaml.safe_load((engine / "rules.yaml").read_text(encoding="utf8"))
        validate_case(case, canonical)
        if canonical["station"]["minutes"] != rules["station"]["minutes"] or canonical["sp"]["prompted_item_score_cap"] != rules["sp"]["prompted_item_score_cap"]:
            raise ValueError("Word and practice rules disagree on timing or prompt cap")
        payload["完整教案.docx"], payload["Word結構檢核.txt"] = build_word(engine, payload["教案內容.yaml"])
    output = Path(output)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise FileExistsError("Refusing to overwrite an existing export; use a new output directory.")
    output.mkdir(parents=True, exist_ok=True)
    manifest = {"station_id": case["station_id"], "case_version": case["case_version"],
                "source_sha256": hashlib.sha256(Path(case_path).read_bytes()).hexdigest(),
                "rules_sha256": hashlib.sha256(Path(rules_path).read_bytes()).hexdigest(),
                "runtime_prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "files": {}}
    for name, content in payload.items():
        target = output / name
        with target.open("xb") as stream:
            stream.write(content if isinstance(content, bytes) else content.encode("utf8"))
        manifest["files"][name] = hashlib.sha256(target.read_bytes()).hexdigest()
    with (output / "package-manifest.json").open("x", encoding="utf8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", nargs="?")
    p.add_argument("--items", type=int, help="Checklist size for --plan")
    p.add_argument("--rules", type=Path)
    p.add_argument("--engine", type=Path, help="Trusted local OSCE-development checkout for Word build and validation")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", choices=["history","communication","explanation"])
    mode.add_argument("--out")
    mode.add_argument("--check", action="store_true", help="Validate case only, without writing files")
    args = p.parse_args()
    rules = args.rules or (args.engine / "rules.yaml" if args.engine else SKILLS.parent.parent / "rules.practice.yaml")
    if not rules.is_file():
        p.error("Provide --rules PATH or --engine PATH to a local OSCE-development checkout")
    if args.plan:
        if args.case:
            p.error("--plan does not take a case file")
        config = yaml.safe_load(rules.read_text(encoding="utf8"))
        n = config["checklist"]["items_default"] if args.items is None else args.items
        print(json.dumps(blueprint(args.plan,n,config),ensure_ascii=False,indent=2))
        return
    if not args.case or args.items is not None:
        p.error("Supply a case file. --items is only for --plan")
    if args.check:
        case = json.loads(Path(args.case).read_text(encoding="utf8"))
        validate_case(case, yaml.safe_load(rules.read_text(encoding="utf8")))
        items = case["rubric"]["items"]
        print("Structure OK",case["station_id"],case["schema_version"],len(items),"items",2*len(items),"points",
              {k:sum(i[k] for i in items) for k in ("star","main_construct","generic","lqqopera")})
        return
    export_case(args.case, rules, args.out, args.engine)
    print("Validated and exported OSCE practice package.")


if __name__ == "__main__":
    main()
