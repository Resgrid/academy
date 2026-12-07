"""Select the rendered real-screen companion for every public topic guide."""
import hashlib
import json
from pathlib import Path
import re

from media_delivery import sha_file

ASSETS = {'video': '.mp4', 'poster': '.jpg', 'captions': '.vtt', 'chapters': '.chapters.json'}
PUBLIC_FILES = {'video': 'walkthrough.mp4', 'poster': 'poster.jpg',
                'captions': 'captions.vtt', 'chapters': 'chapters.json'}
KIND = 'Narrated topic walkthrough'


def storyboard_sha256(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def verify_topic_media(sources, topics):
    directory = sources / 'topic-videos'
    manifest = json.loads((directory / 'manifest.json').read_text())
    storyboards = json.loads((directory / 'storyboards.json').read_text())
    ids = {topic['id'] for topic in topics}
    if ids != set(manifest) or ids != set(storyboards):
        raise ValueError('Every topic guide needs a rendered, narrated walkthrough.')

    def verify(relative, digest):
        path = sources / relative
        if ('..' in Path(relative).parts or path.is_symlink() or sources not in path.resolve().parents
                or not path.is_file() or not path.stat().st_size
                or sha_file(path) != digest):
            raise ValueError(f'Missing or changed topic walkthrough source: {relative}')

    result = []
    for topic in topics:
        ident = topic['id']
        if not re.fullmatch(r'[a-z0-9-]+', ident):
            raise ValueError(f'Invalid topic walkthrough id: {ident}')
        entry = manifest[ident]
        rows = storyboards[ident]
        captures = entry['captures']
        if (not rows or entry['storyboard_sha256'] != storyboard_sha256(rows)
                or set(captures) != {row['capture'] for row in rows}):
            raise ValueError(f'Topic walkthrough needs to be rendered again: {ident}')
        for relative, digest in captures.items():
            if not (relative.startswith(('captures/', 'topic-videos/captures/'))
                    and Path(relative).suffix.lower() in {'.jpg', '.png'}):
                raise ValueError(f'Topic walkthrough needs actual Resgrid screen captures: {ident}')
            verify(relative, digest)
        for key, suffix in ASSETS.items():
            verify(f'topic-videos/{ident}{suffix}', entry['assets'][key])
        result.append({'id': ident, 'kind': KIND,
                       **{key: topic['href'] + name for key, name in PUBLIC_FILES.items()}})
    return result
