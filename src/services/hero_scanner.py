import re
from pathlib import Path
from src.models import HeroBundleGroup

SPINE_BUNDLE_PATTERN = re.compile(
    r'^(?:earlyres_)?roles_showroles_spine_(hero\d+)(?:_(hero\d+[a-zA-Z]?))?_depend_\d+\.ab$'
)
PREFAB_BUNDLE_PATTERN = re.compile(
    r'^(?:earlyres_)?roles_showroles_prefabs_(hero\d+)_\d+\.ab$'
)
MIN_SELF_CONTAINED_PREFAB_BYTES = 32 * 1024

def parse_hero_number(hero_id: str) -> int | None:
    match = re.search(r'hero(\d+)', hero_id)
    if match:
        return int(match.group(1))
    return None

def classify_hero_type(hero_id: str) -> str:
    num = parse_hero_number(hero_id)
    if num is None:
        return "Unknown"
    
    if num > 10000:
        return "Skin"
    if num >= 5000:
        return "Unknown"
    if num > 1200:
        return "Collab"
    return "Original"

class HeroScanner:
    def __init__(self, bundle_folder: str):
        self.bundle_folder = Path(bundle_folder)

    def scan(self) -> list[HeroBundleGroup]:
        if not self.bundle_folder.exists() or not self.bundle_folder.is_dir():
            return []

        groups_map = {}
        prefab_candidates = []
        for file_path in sorted(self.bundle_folder.iterdir(), key=lambda p: p.name):
            if not file_path.is_file() or not file_path.name.endswith('.ab'):
                continue
            
            match = SPINE_BUNDLE_PATTERN.match(file_path.name)
            if match:
                main_id = match.group(1)
                variant_id = match.group(2)
                
                if main_id not in groups_map:
                    groups_map[main_id] = {
                        'hero_id': main_id,
                        'hero_number': parse_hero_number(main_id),
                        'hero_type': classify_hero_type(main_id),
                        'variant_ids': set(),
                        'bundle_files': [],
                        'total_size': 0,
                        'source_kind': 'spine',
                    }
                
                if variant_id:
                    groups_map[main_id]['variant_ids'].add(variant_id)
                groups_map[main_id]['bundle_files'].append(file_path)
                groups_map[main_id]['total_size'] += file_path.stat().st_size
                continue

            prefab_match = PREFAB_BUNDLE_PATTERN.match(file_path.name)
            if prefab_match:
                size = file_path.stat().st_size
                if size >= MIN_SELF_CONTAINED_PREFAB_BYTES:
                    prefab_candidates.append((prefab_match.group(1), file_path, size))

        for main_id, file_path, size in prefab_candidates:
            if main_id in groups_map:
                continue
            groups_map[main_id] = {
                'hero_id': main_id,
                'hero_number': parse_hero_number(main_id),
                'hero_type': classify_hero_type(main_id),
                'variant_ids': set(),
                'bundle_files': [file_path],
                'total_size': size,
                'source_kind': 'prefab',
            }

        results = []
        for main_id, data in groups_map.items():
            file_count = len(data['bundle_files'])
            if data['source_kind'] == 'prefab':
                status = "Ready"
            else:
                status = "Ready" if file_count >= 2 else "Partial"
            
            group = HeroBundleGroup(
                hero_id=data['hero_id'],
                hero_number=data['hero_number'],
                hero_type=data['hero_type'],
                variant_ids=sorted(data['variant_ids']),
                bundle_files=data['bundle_files'],
                file_count=file_count,
                total_size=data['total_size'],
                status=status
            )
            results.append(group)
            
        return sorted(results, key=lambda x: x.hero_number if x.hero_number else 0)
