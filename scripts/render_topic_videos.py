"""Assemble narrated topic overviews from retained narration and real Resgrid captures."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from media_delivery import sha_file
from topic_media import ASSETS, storyboard_sha256

SOURCES = Path(__file__).resolve().parents[1] / 'sources'
FPS = 25
SAMPLE_RATE = 48000


def seconds(value):
    hours, minutes, seconds = map(float, value.split(':'))
    return hours * 3600 + minutes * 60 + seconds


def timestamp(value):
    whole, ms = divmod(round(value * 1000), 1000)
    minutes, sec = divmod(whole, 60)
    hours, minute = divmod(minutes, 60)
    return f'{hours:02}:{minute:02}:{sec:02}.{ms:03}'


def caption_cues(path):
    return [(seconds(start), seconds(end), text) for start, end, text in
            re.findall(r'(?m)^([\d:.]+) --> ([\d:.]+)\n(.+(?:\n[^\n]+)*)', path.read_text())]


def plan(sources, ident, storyboard):
    media = sources / 'media'
    chapters = json.loads((media / f'{ident}.chapters.json').read_text())
    cues = caption_cues(media / f'{ident}.vtt')
    parts, captions, timeline = [], ['WEBVTT'], []
    at = 0
    for row in storyboard:
        chapter = chapters[row['chapter'] - 1]
        start = round(row.get('start', chapter['start']), 3)
        end = round(row.get('end', chapter['end']), 3)
        if any((a < start < b or a < end < b) for a, b, _ in cues):
            raise ValueError(f'{ident}: the cut at {start} or {end} splits a caption.')
        selected = [(a, b, text) for a, b, text in cues if start <= a < end]
        if not selected:
            raise ValueError(f'{ident}: the slide at {start} needs narration.')
        length = math.ceil(round((end - start) * 1000) * FPS / 1000) / FPS
        title = row.get('title', chapter['title'])
        timeline.append({'title': title, 'start': round(at, 3), 'end': round(at + length, 3)})
        captions.extend(f'{timestamp(at + a - start)} --> {timestamp(at + b - start)}\n{text}'
                        for a, b, text in selected)
        parts.append((row, title, start, end, length))
        at += length
    return parts, '\n\n'.join(captions) + '\n', timeline


def slide(sources, row, title, path, font_path):
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    frame = Image.new('RGB', (1920, 1080), '#102335')
    draw = ImageDraw.Draw(frame)
    heading = ImageFont.truetype(font_path, 52)
    label = ImageFont.truetype(font_path, 24)
    draw.text((58, 30), 'RESGRID ACADEMY', font=label, fill='#9dd9cb')
    draw.text((58, 65), title, font=heading, fill='white')
    if draw.textlength(title, font=heading) > 1804:
        raise ValueError(f'Slide title does not fit: {title}')
    with Image.open(sources / row['capture']) as original:
        capture = original.convert('RGB')
    if 'crop' in row:
        capture = capture.crop(row['crop'])
    capture = ImageOps.contain(capture, (1804, 812), Image.Resampling.LANCZOS)
    x, y = (1920 - capture.width) // 2, 139 + (812 - capture.height) // 2
    draw.rectangle((x - 1, y - 1, x + capture.width, y + capture.height), outline='#60819a')
    frame.paste(capture, (x, y))
    draw.text((58, 973), row.get('source_label', 'Resgrid · Training department'),
              font=label, fill='#c9dfe8')
    frame.save(path, quality=93, subsampling=0)


def run(ffmpeg, *arguments):
    result = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', *map(str, arguments)],
                            capture_output=True, check=False)
    if result.returncode:
        raise ValueError(result.stderr.decode().strip())


def render(sources, ident, storyboard, *, ffmpeg, font):
    directory = sources / 'topic-videos'
    parts, captions, chapters = plan(sources, ident, storyboard)
    with tempfile.TemporaryDirectory(prefix=f'academy-{ident}-') as temporary:
        work = Path(temporary)
        listing, filters = [], []
        for index, (row, title, start, end, length) in enumerate(parts):
            frame = work / f'{index}.jpg'
            slide(sources, row, title, frame, font)
            listing += [f"file '{frame.name}'", f'duration {length:.3f}']
            first, last = (round(t * SAMPLE_RATE) for t in (start, end))
            samples = round(length * SAMPLE_RATE)
            filters.append(f'[1:a]aresample={SAMPLE_RATE},atrim=start_sample={first}:end_sample={last},'
                           f'asetpts=N/SR/TB,apad=whole_len={samples}[a{index}]')
        listing.append(f"file '{len(parts) - 1}.jpg'")
        concat = work / 'slides.txt'
        concat.write_text('\n'.join(listing) + '\n')
        audio = ''.join(f'[a{i}]' for i in range(len(parts))) + f'concat=n={len(parts)}:v=0:a=1,asetpts=N/SR/TB[audio]'
        output = work / 'topic.mp4'
        run(ffmpeg, '-f', 'concat', '-safe', '0', '-i', concat,
            '-i', sources / 'media' / f'{ident}.mp4', '-filter_complex', ';'.join([*filters, audio]),
            '-map', '0:v', '-map', '[audio]', '-vf', f'fps={FPS}', '-t', chapters[-1]['end'],
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19', '-pix_fmt', 'yuv420p',
            '-threads', '3', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', output)
        run(ffmpeg, '-xerror', '-i', output, '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-')
        (directory / f'{ident}.mp4').write_bytes(output.read_bytes())
        (directory / f'{ident}.jpg').write_bytes((work / '0.jpg').read_bytes())
        (directory / f'{ident}.vtt').write_text(captions)
        (directory / f'{ident}.chapters.json').write_text(json.dumps(chapters, ensure_ascii=False, indent=2) + '\n')
    assets = {key: sha_file(directory / (ident + suffix)) for key, suffix in ASSETS.items()}
    captures = {row['capture']: sha_file(sources / row['capture']) for row in storyboard}
    print(f'{ident}: {len(parts)} slides, {chapters[-1]["end"]} seconds', flush=True)
    return ident, {'assets': assets, 'captures': captures,
                   'storyboard_sha256': storyboard_sha256(storyboard)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ffmpeg', required=True)
    parser.add_argument('--font', required=True, help='A bold TrueType font file, such as Arial Bold.')
    parser.add_argument('--workers', type=int, default=3)
    args = parser.parse_args()
    directory = SOURCES / 'topic-videos'
    storyboards = json.loads((directory / 'storyboards.json').read_text())

    def assemble(item):
        return render(SOURCES, *item, ffmpeg=args.ffmpeg, font=args.font)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        manifest = dict(pool.map(assemble, storyboards.items()))
    (directory / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
