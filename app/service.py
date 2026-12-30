"""The sole live owner of channels, PA state, and periodic scheduling."""
import asyncio
import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
_venv_site = Path(__file__).resolve().parents[1] / 'venv/Lib/site-packages'
if _venv_site.is_dir():
    sys.path.insert(1, str(_venv_site))
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')
from platform_compat import lock_file, open_lock_file, umask_private

umask_private()

from assistant import PA
from brain import dump
from ledger import DATA, ROOT, Ledger, now
import agenda
import channels
import routines
import workers


async def main():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    (ROOT / 'logs').mkdir(mode=0o700, parents=True, exist_ok=True)
    (ROOT / 'work/diary').mkdir(mode=0o700, parents=True, exist_ok=True)
    d = Ledger()
    lock = open_lock_file(DATA / 'service.lock')
    lock_file(lock, blocking=False)
    log = logging.getLogger()
    log.setLevel(logging.WARNING)
    handler = RotatingFileHandler(ROOT / 'logs/service.log', maxBytes=1024**2, backupCount=3, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    profile = DATA / 'pi'
    profile.mkdir(mode=0o700, exist_ok=True)
    for name in ('models.json', 'settings.json'):
        template = Path(__file__).with_name('pi-' + name)
        if not template.exists() and name == 'models.json':
            template = Path(__file__).with_name('pi-models.example.json')
        if template.exists() and not (profile / name).exists():
            with (profile / name).open('xb') as out:
                out.write(template.read_bytes())
        if name == 'models.json' and Path(__file__).with_name('pi-models.json').exists():
            if json.loads((profile / name).read_text(encoding='utf-8')) != json.loads(
                Path(__file__).with_name('pi-models.json').read_text(encoding='utf-8')
            ):
                raise ValueError('请核对 Pi 套餐入口')
    p = PA(d)
    if '--preflight' in sys.argv:
        report = {}

        def check():
            import task_board

            out = task_board.read(limit=1)
            return [out['active_roots']] if out.get('live') else [0, out.get('error')]

        for name, fn in [
            ('board', check),
            ('feishu', channels.probe),
            ('workers', workers.sessions),
            ('agenda', agenda.listing),
        ]:
            try:
                out = await asyncio.to_thread(fn)
                report[name] = out if name == 'board' else len(out) if isinstance(out, list) else bool(out)
            except Exception as e:
                report[name] = type(e).__name__
        try:
            result = await p.brain.chat(p.soul, '本轮主人原话：今天辛苦啦', [], lambda *a: None)
            report['chat'] = len(result) > 0
        except Exception as e:
            report['chat'] = type(e).__name__
        (DATA / 'preflight.json').write_text(dump(report), encoding='utf-8')
        return
    d.set('feishu', '连接中')
    d.set('weixin', '连接中')
    d.set('started', time.time())
    if not d.get('origin'):
        d.set('origin', time.time())
    if not d.get('journal_from'):
        d.set('journal_from', str(now().date()))
    await p.boot()
    async with asyncio.TaskGroup() as group:
        group.create_task(d.outbox())
        group.create_task(channels.listen(p.receive, p.health, d))
        group.create_task(routines.background(p))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except BaseException as exc:
        import traceback

        for x in getattr(exc, 'exceptions', [exc]):
            logging.error(
                'service %s %s',
                type(x).__name__,
                [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(x.__traceback__)[-6:]],
            )
        raise SystemExit(1)
