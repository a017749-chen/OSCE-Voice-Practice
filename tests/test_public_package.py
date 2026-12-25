"""Offline tests of the publicly distributed case validator and exporter."""
from pathlib import Path
import copy
import importlib.util
import json
import tempfile
import unittest
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / '.agents/skills/osce-practice-coordinator/scripts/package_case.py'
spec = importlib.util.spec_from_file_location('osce_packer', SCRIPT)
packer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packer)
rules = yaml.safe_load((ROOT / 'rules.practice.yaml').read_text(encoding='utf-8'))
cases = {name: json.loads((ROOT / 'examples' / name / 'case.json').read_text(encoding='utf-8'))
         for name in ('HX-001', 'COM-001', 'EXP-001')}


class PublicPackageTests(unittest.TestCase):
    def test_all_examples_pass_practice_rules(self):
        self.assertEqual(
            {case['station_type'] for case in cases.values()},
            {'history', 'communication', 'explanation'},
        )
        for case in cases.values():
            packer.validate_case(case, rules)

    def test_cases_are_fictional_and_scores_match(self):
        for case in cases.values():
            self.assertTrue(case['fictional'])
            self.assertEqual(case['rubric']['max_score'], 2 * len(case['rubric']['items']))

    def test_blueprint_limits_for_all_permitted_sizes(self):
        for kind in ('history', 'communication', 'explanation'):
            for n in range(10, 16):
                plan = packer.blueprint(kind, n, rules)
                self.assertEqual(sum(plan['suggested_allocation'].values()), n)
                self.assertEqual(plan['max_score'], 2 * n)
                self.assertEqual(plan['main_min'], (n + 1) // 2)
                self.assertEqual(plan['lqqopera_max'], n * 3 // 10 if kind == 'history' else 0)
            for n in (9, 16):
                with self.assertRaises(ValueError):
                    packer.blueprint(kind, n, rules)

    def test_unlinked_prompt_marker_is_rejected(self):
        case = copy.deepcopy(cases['HX-001'])
        case['rubric']['items'][0]['sp_prompted'] = True
        with self.assertRaisesRegex(ValueError, 'sp_prompted'):
            packer.validate_case(case, rules)

    def test_new_case_requires_task_and_competency_coverage(self):
        for field in ('task', 'competency'):
            case = copy.deepcopy(cases['COM-001'])
            for item in case['rubric']['items']:
                item[field] = 1
            with self.assertRaisesRegex(ValueError, 'Every ' + field):
                packer.validate_case(case, rules)

    def test_excess_sub_items_and_duplicate_anchors_are_rejected(self):
        case = copy.deepcopy(cases['EXP-001'])
        item = case['rubric']['items'][0]
        item['sub_items'].append('額外子行為')
        with self.assertRaisesRegex(ValueError, 'sub_items'):
            packer.validate_case(case, rules)
        item['sub_items'].pop()
        item['anchors']['1'] = item['anchors']['2']
        with self.assertRaisesRegex(ValueError, 'duplicate anchors'):
            packer.validate_case(case, rules)

    def test_candidate_view_rejects_internal_keys_next_to_chinese(self):
        case = copy.deepcopy(cases['HX-001'])
        case['candidate']['tasks'][0] = '依據（H02）詢問病人'
        with self.assertRaisesRegex(ValueError, 'hidden references'):
            packer.validate_case(case, rules)

    def test_repeated_teachback_without_correction_is_rejected(self):
        case = copy.deepcopy(cases['COM-001'])
        for row in case['sp']['dialogue']:
            if 'Teach-back' in row['frame']:
                row['sp'] = '我還是這樣想。'
        with self.assertRaisesRegex(ValueError, 'distinct initial and corrected'):
            packer.validate_case(case, rules)

    def test_wrong_total_is_rejected(self):
        case = copy.deepcopy(cases['HX-001'])
        case['rubric']['max_score'] = 29
        with self.assertRaises(ValueError):
            packer.validate_case(case, rules)

    def test_missing_fact_is_rejected(self):
        case = copy.deepcopy(cases['HX-001'])
        case['rubric']['items'][0]['fact_ids'] = ['MISSING']
        with self.assertRaises(ValueError):
            packer.validate_case(case, rules)

    def test_duplicate_fact_is_rejected(self):
        case = copy.deepcopy(cases['HX-001'])
        case['facts'][1]['id'] = case['facts'][0]['id']
        with self.assertRaises(ValueError):
            packer.validate_case(case, rules)

    def test_unmarked_prompt_cap_is_rejected(self):
        case = copy.deepcopy(cases['COM-001'])
        next(i for i in case['rubric']['items'] if i['id'] == 'C07')['sp_prompted'] = False
        with self.assertRaises(ValueError):
            packer.validate_case(case, rules)

    def test_missing_teachback_is_rejected(self):
        for name in ('COM-001', 'EXP-001'):
            case = copy.deepcopy(cases[name])
            case['sp']['dialogue'] = [d for d in case['sp']['dialogue'] if 'Teach-back' not in d['frame']]
            with self.assertRaises(ValueError):
                packer.validate_case(case, rules)

    def test_non_history_rejects_lqqopera_marker(self):
        for name in ('COM-001', 'EXP-001'):
            case = copy.deepcopy(cases[name])
            case['rubric']['items'][1]['lqqopera'] = True
            with self.assertRaises(ValueError):
                packer.validate_case(case, rules)

    def test_missing_baseline_fact_coverage_is_rejected(self):
        for name, target_fact_id in (('HX-001', 'F12'), ('COM-001', 'F14'), ('EXP-001', 'F11')):
            case = copy.deepcopy(cases[name])
            for fact in case['facts']:
                if fact['id'] == target_fact_id:
                    fact['trigger'] = '詢問一般近況'
                    fact['response'] = '最近跟平常一樣。'
            with self.assertRaises(ValueError):
                packer.validate_case(case, rules)

    def test_prompts_embed_current_runtime_and_feedback_instructions(self):
        expected_runtime = packer.runtime_text(rules)
        idea_prompt = (ROOT / 'prompts/idea-to-case.txt').read_text(encoding='utf-8')
        sp_prompt = (ROOT / 'prompts/standardized-patient.txt').read_text(encoding='utf-8')
        self.assertIn(expected_runtime, idea_prompt)
        self.assertTrue(sp_prompt.endswith(expected_runtime))

    def test_committed_exports_stay_synced_with_case_json(self):
        for name in cases:
            source = ROOT / 'examples' / name / 'case.json'
            with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
                output = Path(tmp) / 'output'
                packer.export_case(source, ROOT / 'rules.practice.yaml', output)
                for exported, committed in (
                    ('考生指引.md', 'candidate.md'),
                    ('完整教案.md', 'lesson.md'),
                    ('語音演練包.txt', 'voice-packet.txt'),
                    ('教案內容.yaml', 'lesson.yaml'),
                ):
                    self.assertEqual(
                        (output / exported).read_text(encoding='utf-8'),
                        (ROOT / 'examples' / name / committed).read_text(encoding='utf-8'),
                        msg=f'{name}/{committed} is out of sync with case.json',
                    )

    def test_candidate_guide_has_no_internal_report_keys(self):
        for name, case in cases.items():
            guide = packer.candidate_text(case, rules)
            for key in case['candidate']['report']:
                self.assertNotIn(f'- {key}：', guide, msg=f'{name}: raw key {key} shown to the candidate')
            self.assertIn('- 生命徵象：', guide)

    def test_export_embeds_the_case_and_refuses_to_overwrite(self):
        source = ROOT / 'examples/HX-001/case.json'
        before = source.read_bytes()
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            output = Path(tmp) / 'output'
            packer.export_case(source, ROOT / 'rules.practice.yaml', output)
            packet = (output / '語音演練包.txt').read_text(encoding='utf-8')
            payload = packet.split('【病例資料 JSON 僅依規則使用，結束前不要完整朗讀】\n', 1)[1]
            self.assertEqual(json.loads(payload), cases['HX-001'])
            with self.assertRaises(FileExistsError):
                packer.export_case(source, ROOT / 'rules.practice.yaml', output)
        self.assertEqual(source.read_bytes(), before)

    def test_public_word_is_valid_and_has_no_company_metadata(self):
        for case in cases:
            with zipfile.ZipFile(ROOT / 'examples' / case / 'lesson.docx') as word:
                self.assertIsNone(word.testzip())
                core = word.read('docProps/core.xml').decode('utf-8')
                app = word.read('docProps/app.xml').decode('utf-8')
                self.assertNotIn('lastModifiedBy', core)
                self.assertNotIn('Company', app)


if __name__ == '__main__':
    unittest.main()
