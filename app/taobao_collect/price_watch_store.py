from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit
import uuid


def canonical_product_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    host = parsed.hostname
    pid = (parse_qs(parsed.query).get('id') or [''])[0]
    if (
        parsed.scheme != 'https'
        or host not in {'item.taobao.com', 'detail.tmall.com'}
        or parsed.path != '/item.htm'
        or parsed.username
        or parsed.password
        or parsed.port
        or not re.fullmatch(r'\d{5,20}', pid)
    ):
        raise ValueError('仅支持淘宝或天猫买家端单个商品的 HTTPS 链接')
    return f'https://{host}/item.htm?id={pid}'


def parse_price(text: str) -> Decimal:
    value = str(text).strip()
    if not re.fullmatch(r'[¥￥]?\s*\d[\d,]*(?:\.\d{1,4})?\s*元?', value):
        raise ValueError('价格必须是明确的单个金额，请选择固定规格的价格位置')
    value = re.sub(r'[¥￥,元\s]', '', value)
    try:
        price = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('无效价格') from exc
    if not price.is_finite() or price <= 0:
        raise ValueError('价格必须大于零')
    return price


def _settings(values: dict) -> dict:
    try:
        threshold = Decimal(str(values.get('threshold_percent', '5')))
        raw_interval = str(values.get('interval_minutes', 60))
        interval = int(raw_interval)
        if not re.fullmatch(r'\d+', raw_interval):
            raise ValueError('interval_minutes must be an integer')
        valid = threshold.is_finite() and 0 < threshold <= 1000
        valid &= 1 <= interval <= 10080
        if not valid:
            raise ValueError('out of range')
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise ValueError('阈值须大于 0，频率须为 1–10080 分钟') from exc
    return {
        'threshold_percent': str(threshold),
        'interval_minutes': interval,
        'label': str(values.get('label') or '').strip()[:120],
        'price_selector': str(values.get('price_selector') or '').strip()[:500],
        'notify_bot_id': str(values.get('notify_bot_id') or '').strip()[:100],
    }


class PriceWatchRepository:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS watches (
                    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS samples (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    watch_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alerts (
                    id TEXT PRIMARY KEY, watch_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL, payload TEXT NOT NULL
                );
            """)
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _save(db, watch):
        db.execute(
            'UPDATE watches SET payload=? WHERE id=?',
            (json.dumps(watch, ensure_ascii=False), watch['id']),
        )

    def create(self, owner_id: str, values: dict) -> dict:
        watch = {
            'id': str(uuid.uuid4()),
            'owner_id': owner_id,
            'url': canonical_product_url(values['url']),
            **_settings(values),
            'paused': False,
            'status': 'pending',
            'last_error': '',
            'last_price': None,
            'basis': '',
            'last_checked_at': None,
            'next_due_at': None,
            'revision': 1,
        }
        with self._db() as db:
            count = db.execute(
                'SELECT count(*) FROM watches WHERE owner_id=?',
                (owner_id,),
            ).fetchone()[0]
            if count >= 100:
                raise ValueError('每个用户最多设置 100 个单品价格监控')
            db.execute(
                'INSERT INTO watches VALUES (?, ?, ?)',
                (watch['id'], owner_id, json.dumps(watch, ensure_ascii=False)),
            )
        return watch

    def list_watches(self, owner_id: str | None = None) -> list[dict]:
        with self._db() as db:
            query = 'SELECT payload FROM watches'
            args = ()
            if owner_id is not None:
                query += ' WHERE owner_id=?'
                args = (owner_id,)
            return [json.loads(row[0]) for row in db.execute(query, args)]

    def get(self, owner_id: str | None, watch_id: str) -> dict:
        with self._db() as db:
            row = db.execute(
                'SELECT owner_id, payload FROM watches WHERE id=?',
                (watch_id,),
            ).fetchone()
            if row is None or (owner_id is not None and row[0] != owner_id):
                raise KeyError(watch_id)
            return json.loads(row[1])

    def update(self, owner_id: str, watch_id: str, values: dict) -> dict:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT payload FROM watches WHERE id=? AND owner_id=?',
                (watch_id, owner_id),
            ).fetchone()
            if row is None:
                raise KeyError(watch_id)
            watch = json.loads(row[0])
            settings = _settings({**watch, **values})
            if settings['price_selector'] != watch['price_selector']:
                watch.update(last_price=None, basis='')
            watch.update(settings)
            if 'paused' in values:
                watch['paused'] = bool(values['paused'])
                watch['status'] = 'paused' if watch['paused'] else 'pending'
            watch['revision'] += 1
            watch['next_due_at'] = None
            self._save(db, watch)
        return watch

    def claim(
        self, watch_id: str, now: datetime, *, force: bool
    ) -> dict | None:
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT payload FROM watches WHERE id=?',
                (watch_id,),
            ).fetchone()
            if row is None:
                raise KeyError(watch_id)
            watch = json.loads(row[0])
            due = watch['next_due_at']
            if watch['paused'] or (
                not force and due and datetime.fromisoformat(due) > now
            ):
                return None
            watch['next_due_at'] = (
                now + timedelta(minutes=watch['interval_minutes'])
            ).isoformat()
            self._save(db, watch)
            return watch

    def record(self, watch: dict, sample: dict, now: datetime) -> dict | None:
        price = parse_price(sample['price_text'])
        basis = str(sample.get('basis') or 'public')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = json.loads(
                db.execute(
                    'SELECT payload FROM watches WHERE id=?',
                    (watch['id'],),
                ).fetchone()[0]
            )
            if current['revision'] != watch['revision'] or current['paused']:
                raise ValueError('监控设置已修改，本次价格未入账，请重新采集')
            old = current['last_price']
            if old is not None and basis != current['basis']:
                raise ValueError('页面价格口径变化，已保留原价格，请人工复核')
            alert = None
            if old is not None:
                previous = Decimal(old)
                change = (price - previous) * 100 / previous
                threshold = Decimal(current['threshold_percent'])
                if abs(price - previous) * 100 > previous * threshold:
                    alert = {
                        'id': str(uuid.uuid4()),
                        'watch_id': watch['id'],
                        'label': watch['label'],
                        'url': watch['url'],
                        'old_price': old,
                        'new_price': str(price),
                        'change_percent': str(
                            change.quantize(Decimal('.0001'))
                        ),
                        'direction': 'up' if change > 0 else 'down',
                        'created_at': now.isoformat(),
                        'acknowledged': False,
                        'notification_status': (
                            'pending' if watch['notify_bot_id'] else 'disabled'
                        ),
                    }
                    db.execute(
                        'INSERT INTO alerts VALUES (?, ?, ?, ?)',
                        (
                            alert['id'],
                            watch['id'],
                            watch['owner_id'],
                            json.dumps(alert, ensure_ascii=False),
                        ),
                    )
            record = {
                'price': str(price),
                'basis': basis,
                'observed_at': now.isoformat(),
                'screenshot_id': str(sample.get('screenshot_id') or ''),
            }
            db.execute(
                'INSERT INTO samples (watch_id, owner_id, payload) '
                'VALUES (?, ?, ?)',
                (watch['id'], watch['owner_id'], json.dumps(record)),
            )
            current.update(
                last_price=str(price),
                basis=basis,
                status='ok',
                last_error='',
                last_checked_at=now.isoformat(),
            )
            self._save(db, current)
            return alert

    def failure(self, watch: dict, status: str, message: str, now: datetime):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT payload FROM watches WHERE id=?',
                (watch['id'],),
            ).fetchone()
            current = json.loads(row[0])
            if current['revision'] != watch['revision']:
                return
            current.update(
                status=status,
                last_error=message[:300],
                last_checked_at=now.isoformat(),
            )
            if status == 'human_required':
                current['paused'] = True
            self._save(db, current)

    def history(self, owner_id: str, watch_id: str, limit=200) -> list[dict]:
        self.get(owner_id, watch_id)
        with self._db() as db:
            rows = db.execute(
                'SELECT payload FROM samples WHERE owner_id=? AND watch_id=? '
                'ORDER BY seq DESC LIMIT ?',
                (owner_id, watch_id, limit),
            ).fetchall()
            return [json.loads(row[0]) for row in reversed(rows)]

    def alerts(self, owner_id: str, limit=200) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                'SELECT payload FROM alerts WHERE owner_id=? '
                'ORDER BY rowid DESC LIMIT ?',
                (owner_id, limit),
            ).fetchall()
            return [json.loads(row[0]) for row in rows]

    def _update_alert(self, owner_id, alert_id, values):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT payload FROM alerts WHERE id=? AND owner_id=?',
                (alert_id, owner_id),
            ).fetchone()
            if row is None:
                raise KeyError(alert_id)
            alert = {**json.loads(row[0]), **values}
            db.execute(
                'UPDATE alerts SET payload=? WHERE id=?',
                (
                    json.dumps(alert, ensure_ascii=False),
                    alert_id,
                ),
            )
            return alert

    def acknowledge(self, owner_id: str, alert_id: str) -> dict:
        return self._update_alert(owner_id, alert_id, {'acknowledged': True})

    def notification_result(self, owner_id: str, alert_id: str, ok: bool):
        return self._update_alert(
            owner_id,
            alert_id,
            {
                'notification_status': 'sent' if ok else 'failed',
            },
        )
