"""Modern Edge WebView2 UI host for BH3 V1.9 offline save editor.

All save parsing, validation, backup, conflict detection, and editing rules
delegate strictly to save_editor, editor_engine, and catalog_loader.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import sys

import catalog_loader
import editor_engine
import save_editor

_TAG_RE = re.compile(r'<[^>]+>')
_PREFIXES = ('Avatar_', 'Material_', 'Weapon_', 'Stigmata_', 'Dress_', 'SubSkill_')
_RANK_LABELS = {0: '未解锁', 1: 'B', 2: 'A', 3: 'S', 4: 'SS', 5: 'SSS'}
_CABIN_NAMES = {3: '3 号舱室（指挥中心）', 4: '4 号舱室（枢纽港）', 5: '5 号舱室（炼金炉 / 训练室）'}
_DIFF_NAMES = {1: '普通', 2: '困难', 3: '噩梦'}
_SLOT_NAMES = {1: '武器', 2: '圣痕上', 3: '圣痕中', 4: '圣痕下'}


def _resource_root() -> Path:
    base = getattr(sys, '_MEIPASS', None)
    if base:
        return Path(base)
    return Path(__file__).resolve().parent


def _ui_index_path() -> Path:
    return _resource_root() / 'ui' / 'index.html'


def _clean_text(text_map: dict, row: dict | None, key: str, identity) -> str:
    raw = row.get(key, '') if isinstance(row, dict) else ''
    translated = text_map.get(raw)
    if translated:
        raw = translated
    elif not raw or str(raw).isdigit() or str(raw).startswith(_PREFIXES):
        return f'ID {identity}'
    return _TAG_RE.sub('', str(raw)).strip() or f'ID {identity}'


class WebViewBridge:
    """Thread-safe JS API bridge backed by save_editor and editor_engine."""

    def __init__(self, initial_path: str | None = None):
        self.source: Path | None = None
        self.original: bytes | None = None
        self.loaded_data: dict | None = None
        self.data: dict | None = None
        self.template_name: str | None = None
        self._window = None
        self._catalog: dict | None = None
        self._text_map: dict = {}
        self._catalog_index: dict | None = None
        if initial_path:
            try:
                self.load_path(initial_path)
            except Exception:
                pass

    def attach_window(self, window) -> None:
        self._window = window

    def _ensure_catalog(self) -> dict:
        if self._catalog is None:
            self._catalog = catalog_loader.load_catalog()
            self._text_map = {
                row.get('ID'): row.get('Text')
                for row in self._catalog.get('textmap', [])
                if isinstance(row, dict)
            }
        return self._catalog

    def _rows(self, name: str) -> list:
        val = self._ensure_catalog().get(name, [])
        return val if isinstance(val, list) else []

    def _label(self, row: dict | None, key: str, identity) -> str:
        self._ensure_catalog()
        return _clean_text(self._text_map, row, key, identity)

    def _find(self, rows: list, key: str, value):
        return next((r for r in rows if isinstance(r, dict) and r.get(key) == value), None)

    def _first_login_allowed(self) -> bool:
        if not isinstance(self.data, dict):
            return False
        return self.source is None and self.data.get('main', {}).get('level') == 1

    def _enforce_first_login_invariant(self) -> None:
        if isinstance(self.data, dict) and self.source is None:
            if self.data.get('main', {}).get('level') != 1:
                self.data['is_first_login'] = False

    def _is_dirty(self) -> bool:
        if self.data is None:
            return False
        if self.source is None:
            return True
        return self.data != self.loaded_data

    def _owner_map(self) -> dict[int, dict]:
        owners: dict[int, dict] = {}
        if not isinstance(self.data, dict):
            return owners
        avatar_meta = {r.get('avatarID'): r for r in self._rows('avatardata') if isinstance(r, dict)}
        slot_fields = (
            (1, 'weapon_unique_id'),
            (2, 'stigmata_unique_id_1'),
            (3, 'stigmata_unique_id_2'),
            (4, 'stigmata_unique_id_3'),
        )
        for av in self.data.get('avatar_list', []):
            aid = av.get('avatar_id')
            name = self._label(avatar_meta.get(aid), 'fullName', aid)
            for slot, field in slot_fields:
                uid = av.get(field, 0)
                if uid:
                    owners[uid] = {'avatar_id': aid, 'name': name, 'slot': slot, 'slot_name': _SLOT_NAMES[slot]}
        return owners

    def get_catalog_index(self) -> dict:
        """One-time static catalog payload for fast client-side search & pickers."""
        if self._catalog_index is not None:
            return self._catalog_index
        cat = self._ensure_catalog()

        avatars = []
        for row in self._rows('avatardata'):
            aid = row.get('avatarID')
            if type(aid) is not int or aid <= 0:
                continue
            avatars.append({
                'id': aid,
                'name': self._label(row, 'fullName', aid),
                'unlockStar': row.get('unlockStar', 1),
                'baseAvatarID': row.get('baseAvatarID', 0),
                'fragmentId': row.get('avatarFragmentID', 0),
            })

        dresses = []
        for row in self._rows('dressdata'):
            did = row.get('dressID')
            av_ids = row.get('avatarIDList', [])
            if row.get('dressType') != 1 or type(did) is not int or did <= 0 or not av_ids:
                continue
            dresses.append({
                'id': did,
                'name': self._label(row, 'name', did),
                'avatarIds': list(av_ids),
            })

        weapons = []
        for row in self._rows('weapondata'):
            wid = row.get('ID')
            if type(wid) is not int or wid <= 0:
                continue
            weapons.append({
                'id': wid,
                'kind': 'weapon',
                'slot': '武器',
                'slotNum': 1,
                'name': self._label(row, 'displayTitle', wid),
                'maxLv': row.get('maxLv', 1),
                'cost': row.get('cost', 0),
                'evoId': row.get('evoID', 0),
                'evoMaterial': row.get('evoMaterial', []),
            })

        stigmata = []
        for row in self._rows('stigmatadata'):
            sid = row.get('ID')
            if type(sid) is not int or sid <= 0:
                continue
            bt = row.get('baseType', 0)
            stigmata.append({
                'id': sid,
                'kind': 'stigmata',
                'slot': {1: '圣痕上', 2: '圣痕中', 3: '圣痕下'}.get(bt, '圣痕'),
                'slotNum': bt + 1 if bt in (1, 2, 3) else 0,
                'setId': row.get('setID', 0),
                'canRefine': row.get('canRefine', 0),
                'name': self._label(row, 'displayTitle', sid),
                'maxLv': row.get('maxLv', 1),
                'cost': row.get('cost', 0),
                'evoId': row.get('evoID', 0),
                'evoMaterial': row.get('evoMaterial', []),
            })

        fragment_ids = {r.get('avatarFragmentID') for r in self._rows('avatardata')}
        materials = []
        mat_by_id = {}
        for row in self._rows('materialdata'):
            mid = row.get('ID')
            if type(mid) is not int or mid <= 0:
                continue
            label = self._label(row, 'displayTitle', mid)
            mat_by_id[mid] = label
            if mid in fragment_ids:
                continue
            materials.append({
                'id': mid,
                'name': label,
                'type': row.get('ItemType', ''),
                'limit': row.get('quantityLimit', 9999),
            })

        presets = []
        for p in self._rows('material_presets'):
            items = p.get('items', [])
            if not items:
                continue
            presets.append({
                'id': p.get('id', ''),
                'name': p.get('name', p.get('id', '预设')),
                'items': [
                    {'id': it['id'], 'num': it['num'], 'name': mat_by_id.get(it['id'], f"ID {it['id']}")}
                    for it in items
                ],
            })

        stages = []
        for row in self._rows('stages'):
            sid = row.get('id')
            if type(sid) is not int:
                continue
            stages.append({
                'id': sid,
                'kind': row.get('kind', 'story'),
                'difficulty': row.get('difficulty', 1),
                'difficultyName': _DIFF_NAMES.get(row.get('difficulty'), f"难度 {row.get('difficulty')}"),
                'chapter': row.get('editor_chapter_id', row.get('chapterId', 0)),
                'name': row.get('display_name', str(sid)),
                'maxProgress': row.get('maxProgress', 1),
                'challengeCount': len(row.get('challengeList', [])),
                'unlockPlayerLevel': max(row.get('unlockPlayerLevel', 0), row.get('editor_min_level', 0)),
            })

        sakura_raw = cat.get('sakura', {})
        sakura_stories = [
            {'cycle': r['Cycle'], 'storyId': r['StoryID'], 'part': r['StoryID'] % 100}
            for r in (sakura_raw.get('stories', []) if isinstance(sakura_raw, dict) else [])
            if type(r.get('Cycle')) is int and 1 <= r['Cycle'] <= 4 and type(r.get('StoryID')) is int
        ]

        self._catalog_index = {
            'version': save_editor.EDITOR_VERSION,
            'avatars': avatars,
            'dresses': dresses,
            'weapons': weapons,
            'stigmata': stigmata,
            'materials': materials,
            'materialPresets': presets,
            'stages': stages,
            'sakuraStories': sakura_stories,
            'abyssFloors': cat.get('abyss_floors', 33),
            'storyMissionCount': len(cat.get('story_mission_graph', [])),
        }
        return self._catalog_index

    def get_state(self) -> dict:
        """Return lightweight live account state for all views."""
        cat = self._ensure_catalog()
        if not isinstance(self.data, dict):
            return {
                'version': save_editor.EDITOR_VERSION,
                'hasAccount': False,
                'sourcePath': None,
                'templateName': None,
                'dirty': False,
            }

        account = self.data
        main = account.get('main', {})
        try:
            limits = editor_engine.limits(account, cat)
        except Exception:
            limits = {}

        owners = self._owner_map()
        weapon_meta = {r.get('ID'): r for r in self._rows('weapondata') if isinstance(r, dict)}
        stigmata_meta = {r.get('ID'): r for r in self._rows('stigmatadata') if isinstance(r, dict)}

        owned_avatars = {r.get('avatar_id'): r for r in account.get('avatar_list', []) if isinstance(r, dict)}
        avatar_rows = []
        unlocked_count = 0
        for meta in self._rows('avatardata'):
            aid = meta.get('avatarID')
            if type(aid) is not int or aid <= 0:
                continue
            av = owned_avatars.get(aid, {})
            star = av.get('star', 0)
            if star > 0:
                unlocked_count += 1
            avatar_rows.append({
                'id': aid,
                'name': self._label(meta, 'fullName', aid),
                'star': star,
                'rankLabel': _RANK_LABELS.get(star, str(star)),
                'level': av.get('level', 1),
                'fragment': av.get('fragment', 0),
                'touchGoodfeel': av.get('touch_goodfeel', 0),
                'stageGoodfeel': av.get('stage_goodfeel', 0),
                'dressId': av.get('dress_id', 0),
                'weaponUid': av.get('weapon_unique_id', 0),
                'stig1Uid': av.get('stigmata_unique_id_1', 0),
                'stig2Uid': av.get('stigmata_unique_id_2', 0),
                'stig3Uid': av.get('stigmata_unique_id_3', 0),
            })

        owned_items = set(account.get('has_got_item_id_list', []))
        costume_states = {}
        for row in self._rows('dressdata'):
            did = row.get('dressID')
            if row.get('dressType') == 1 and type(did) is int and did > 0:
                costume_states[str(did)] = did in owned_items

        equipment_rows = []
        for kind in ('weapon', 'stigmata'):
            meta_map = weapon_meta if kind == 'weapon' else stigmata_meta
            for item in account.get(kind + '_list', []):
                uid = item.get('unique_id')
                eid = item.get('id')
                if type(uid) is not int:
                    continue
                meta = meta_map.get(eid, {})
                bt = meta.get('baseType', 0)
                slot = '武器' if kind == 'weapon' else {1: '圣痕上', 2: '圣痕中', 3: '圣痕下'}.get(bt, '圣痕')
                owner_info = owners.get(uid)
                equipment_rows.append({
                    'uid': uid,
                    'id': eid,
                    'kind': kind,
                    'name': self._label(meta, 'displayTitle', eid),
                    'slot': slot,
                    'slotNum': 1 if kind == 'weapon' else (bt + 1 if bt in (1, 2, 3) else 0),
                    'setId': meta.get('setID', 0) if kind == 'stigmata' else 0,
                    'level': item.get('level', 1),
                    'maxLv': meta.get('maxLv', 1),
                    'exp': item.get('exp', 0),
                    'isProtected': bool(item.get('is_protected', False)),
                    'isAffixIdentify': item.get('is_affix_identify', True) if kind == 'stigmata' else True,
                    'owner': owner_info['name'] if owner_info else '',
                    'ownerId': owner_info['avatar_id'] if owner_info else 0,
                    'evoId': meta.get('evoID', 0),
                })

        material_counts = {
            str(r.get('id')): r.get('num', 0)
            for r in account.get('material_list', [])
            if isinstance(r, dict) and type(r.get('id')) is int
        }

        world = account.get('openworld_data', {})
        active_tasks = [r.get('story_id') for r in world.get('cur_story_list', []) if isinstance(r, dict)]
        abyss_rt = account.get('endless_runtime', {})

        cabins = []
        tech_rows = self._rows('cabintechtreedata')
        for ctype in (3, 4, 5):
            cb = self._find(account.get('cabin_list', []), 'type', ctype)
            if cb is None:
                cabins.append({
                    'type': ctype,
                    'name': _CABIN_NAMES[ctype],
                    'unlocked': False,
                    'level': 0,
                    'extendGrade': 0,
                    'techs': [],
                })
            else:
                techs = []
                for t in cb.get('tech_list', []):
                    x, y = t.get('pos_x'), t.get('pos_y')
                    meta = next((r for r in tech_rows if r.get('Cabin') == ctype and r.get('X') == x and r.get('Y') == y), None)
                    techs.append(f"{self._label(meta, 'Title', '科技')} ({x},{y})")
                cabins.append({
                    'type': ctype,
                    'name': _CABIN_NAMES[ctype],
                    'unlocked': True,
                    'level': cb.get('level', 1),
                    'extendGrade': cb.get('extend_grade', 1),
                    'techs': techs,
                })

        return {
            'version': save_editor.EDITOR_VERSION,
            'hasAccount': True,
            'sourcePath': str(self.source) if self.source else None,
            'templateName': self.template_name,
            'dirty': self._is_dirty(),
            'firstLogin': bool(account.get('is_first_login', False)),
            'firstLoginAllowed': self._first_login_allowed(),
            'summary': {
                'unlockedAvatars': unlocked_count,
                'totalAvatars': len(avatar_rows),
                'equipmentCount': len(equipment_rows),
                'equipmentLimit': main.get('equipment_size_limit', 500),
                'stageCount': len(account.get('stage_list', [])),
                'unlockedCostumes': sum(1 for v in costume_states.values() if v),
            },
            'captain': {
                'uid': account.get('uid', 0),
                'nickname': main.get('nickname', '—'),
                'self_desc': main.get('self_desc', '—'),
                'level': main.get('level', 1),
                'exp': main.get('exp', 0),
                'scoin': main.get('scoin', 0),
                'hcoin': main.get('hcoin', 0),
                'stamina': main.get('stamina', 0),
                'friends_point': main.get('friends_point', 0),
                'skill_point': main.get('skill_point', 0),
                'skill_point_limit': main.get('skill_point_limit', 50),
                'equipment_size_limit': main.get('equipment_size_limit', 500),
            },
            'limits': limits,
            'avatars': avatar_rows,
            'costumeStates': costume_states,
            'equipment': equipment_rows,
            'materialCounts': material_counts,
            'sakura': {
                'cycle': world.get('cycle'),
                'activeTasks': active_tasks,
                'finishedCount': len(world.get('finish_story_id_list', [])),
            },
            'abyss': {
                'group': abyss_rt.get('group'),
                'floor': (abyss_rt.get('progress') + 1) if type(abyss_rt.get('progress')) is int else None,
                'maxFloors': cat.get('abyss_floors', 33),
            },
            'cabins': cabins,
        }

    def get_avatar_skills(self, avatar_id: int) -> dict:
        if not isinstance(self.data, dict):
            return {'ok': False, 'error': '尚未打开存档。'}
        aid = int(avatar_id)
        avatar = self._find(self.data.get('avatar_list', []), 'avatar_id', aid) or {}
        meta = self._find(self._rows('avatardata'), 'avatarID', aid) or {}
        skills = []
        if avatar.get('star', 0) > 0:
            allowed = set(meta.get('skillList', []))
            for sub in self._rows('avatarsubskilldata'):
                sid, subid = sub.get('skillId'), sub.get('avatarSubSkillId')
                if sid not in allowed or type(subid) is not int or subid <= 0:
                    continue
                owned_skill = self._find(avatar.get('skill_list', []), 'skill_id', sid) or {}
                owned_sub = self._find(owned_skill.get('sub_skill_list', []), 'sub_skill_id', subid) or {}
                skills.append({
                    'skillId': sid,
                    'subSkillId': subid,
                    'name': self._label(sub, 'name', subid),
                    'level': owned_sub.get('level', 0),
                    'maxLv': sub.get('maxLv', 1),
                })
        return {'ok': True, 'skills': skills}

    def get_stage_status(self, stage_id: int) -> dict:
        if not isinstance(self.data, dict):
            return {'ok': False, 'text': '尚未打开存档。'}
        sid = int(stage_id)
        account = self.data
        saved = self._find(account.get('stage_list', []), 'id', sid)
        if saved is None:
            return {'ok': True, 'status': 'unrecorded', 'text': '当前：尚无关卡记录'}
        stars = saved.get('challenge_index_list', [])
        editor_stars = account.get('stage_editor_stars', {})
        approved = editor_stars.get(str(sid), []) if isinstance(editor_stars, dict) else None
        if not isinstance(stars, list) or not isinstance(approved, list) or any(type(x) is not int for x in stars + approved):
            return {'ok': True, 'status': 'warn', 'text': f"当前进度：{saved.get('progress', 0)} · 星级数据格式异常"}
        stage = self._find(self._rows('stages'), 'id', sid) or {}
        challenge_count = len(stage.get('challengeList', []))
        progress_val, max_progress = saved.get('progress', 0), stage.get('maxProgress', 1)
        if (len(set(stars)) != len(stars) or any(x < 0 or x >= challenge_count for x in stars + approved)
                or type(progress_val) is not int or type(max_progress) is not int):
            return {'ok': True, 'status': 'warn', 'text': '当前进度或星级数据与目录不一致'}
        runtime = account.get('stage_runtime', {})
        receipts = runtime.get('settlements', []) if isinstance(runtime, dict) else []
        if not isinstance(receipts, list):
            receipts = []
        won = any(
            isinstance(r, dict) and r.get('stage_id') == sid and r.get('end_status') == 1
            and isinstance(r.get('response', {}), dict)
            and r.get('response', {}).get('retcode') == 0
            and r.get('response', {}).get('progress') == 1
            for r in receipts
        )
        completed = won and saved.get('is_done') and progress_val >= max_progress
        effective = set(stars) if completed else set(stars) & set(approved)
        return {
            'ok': True,
            'status': 'ok',
            'progress': progress_val,
            'maxProgress': max_progress,
            'recordedStars': len(set(stars)),
            'effectiveStars': len(effective),
            'challengeCount': challenge_count,
            'text': f'当前进度：{progress_val}/{max_progress} · 记录星级：{len(set(stars))}/{challenge_count} · 已确认星级：{len(effective)}/{challenge_count}',
        }

    def load_path(self, path: str) -> dict:
        try:
            p = Path(path)
            raw = p.read_bytes()
            parsed = save_editor.parse(raw)
            self.source = p
            self.original = raw
            self.loaded_data = copy.deepcopy(parsed)
            self.data = copy.deepcopy(parsed)
            self.template_name = None
            return {'ok': True, 'state': self.get_state(), 'message': f'已打开 {p.name}'}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def open_file(self) -> dict:
        if self._window is None:
            return {'ok': False, 'error': '窗口未就绪。'}
        import webview
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=('JSON 存档 (*.json)', '所有文件 (*.*)'),
        )
        if not result:
            return {'ok': False, 'cancelled': True}
        chosen = result[0] if isinstance(result, (list, tuple)) else result
        return self.load_path(chosen)

    def new_template(self, kind: str) -> dict:
        try:
            data = save_editor.load_template(kind)
            raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.source = None
            self.original = raw
            self.loaded_data = copy.deepcopy(data)
            self.data = copy.deepcopy(data)
            self.template_name = kind
            return {'ok': True, 'state': self.get_state(), 'message': f'已新建{kind}，点「保存」后写入文件'}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def set_first_login(self, enabled: bool) -> dict:
        if not isinstance(self.data, dict):
            return {'ok': False, 'error': '请先打开或新建存档。'}
        if not self._first_login_allowed():
            return {'ok': False, 'error': '仅新建存档且舰长等级为 1 时允许切换首次登录。'}
        self.data['is_first_login'] = bool(enabled)
        return {'ok': True, 'state': self.get_state()}

    def apply_op(self, operation: dict) -> dict:
        try:
            if not isinstance(self.data, dict):
                raise ValueError('请先打开或新建存档。')
            cat = self._ensure_catalog()
            changed = editor_engine.apply(self.data, cat, operation)
            self.data = changed
            self._enforce_first_login_invariant()
            return {'ok': True, 'state': self.get_state()}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def apply_all_story_stars(self) -> dict:
        try:
            if not isinstance(self.data, dict):
                raise ValueError('请先打开或新建存档。')
            cat = self._ensure_catalog()
            account = self.data
            groups = {
                (s.get('kind'), s.get('difficulty'), s.get('editor_chapter_id', s.get('chapterId')))
                for s in cat.get('stages', [])
            }
            for kind, diff, chapter in sorted(groups):
                account = editor_engine.apply(
                    account,
                    cat,
                    {'op': 'story_max_stars', 'kind': kind, 'difficulty': diff, 'chapter_id': chapter},
                )
            self.data = account
            return {'ok': True, 'state': self.get_state(), 'message': f'已将全部 {len(groups)} 个支持章节设为满星'}
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def preview_changes(self) -> dict:
        try:
            if not isinstance(self.data, dict) or not isinstance(self.loaded_data, dict):
                raise ValueError('请先打开或新建存档。')
            self._enforce_first_login_invariant()
            save_editor.check_identity(self.loaded_data, self.data)
            changes = save_editor.describe_working_changes(self.loaded_data, self.data)
            if self.source is None:
                changes = [f'从「{self.template_name}」模板创建全新存档'] + changes
            return {
                'ok': True,
                'changes': changes,
                'dirty': self._is_dirty(),
                'sourcePath': str(self.source) if self.source else None,
            }
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def save_current(self) -> dict:
        if not isinstance(self.data, dict):
            return {'ok': False, 'error': '请先打开或新建存档。'}
        if self.source is None:
            return self.save_as()
        try:
            self._enforce_first_login_invariant()
            backup = save_editor.save(self.source, self.original, self.source, self.data)
            reloaded = self.load_path(str(self.source))
            if not reloaded.get('ok'):
                return reloaded
            reloaded['backup'] = str(backup)
            reloaded['message'] = f'已保存，原文件已备份为 {backup.name}'
            return reloaded
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def save_as(self) -> dict:
        if not isinstance(self.data, dict):
            return {'ok': False, 'error': '请先打开或新建存档。'}
        if self._window is None:
            return {'ok': False, 'error': '窗口未就绪。'}
        import webview
        initial_dir = str(self.source.parent) if self.source else str(Path.home() / 'Desktop')
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=initial_dir,
            save_filename='account.json',
            file_types=('JSON 存档 (*.json)', '所有文件 (*.*)'),
        )
        if not result:
            return {'ok': False, 'cancelled': True}
        target = result[0] if isinstance(result, (list, tuple)) else result
        try:
            self._enforce_first_login_invariant()
            if self.source is None:
                save_editor.save_new(target, self.data)
                backup = None
            else:
                backup = save_editor.save(self.source, self.original, target, self.data)
            reloaded = self.load_path(target)
            if not reloaded.get('ok'):
                return reloaded
            if backup:
                reloaded['backup'] = str(backup)
            reloaded['message'] = f'已另存为 {Path(target).name}'
            return reloaded
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}


def launch(initial_path: str | None = None, *, debug: bool = False) -> None:
    import webview

    index_file = _ui_index_path()
    if not index_file.is_file():
        raise FileNotFoundError(f'Missing WebView UI entry: {index_file}')

    bridge = WebViewBridge(initial_path=initial_path)
    window = webview.create_window(
        f'BH3 V1.9 存档修改器 {save_editor.EDITOR_VERSION}',
        url=str(index_file),
        js_api=bridge,
        width=1260,
        height=820,
        min_size=(980, 660),
        background_color='#0f172a',
        on_top=False,
    )
    bridge.attach_window(window)
    webview.start(gui='edgechromium', debug=debug)
