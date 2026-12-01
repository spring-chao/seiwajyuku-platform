"""Durable reading sync requests and bounded recovery using existing audit storage."""
import json
import os
import sqlite3
import time
from calendar import monthrange
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.db import connect, execute, transaction
from app.services import credit_source_imports as sources
from app.services import reading_sync_automation as sync
from app.services.audit import write_audit
from app.services.learning_cycles import _lock_class_for_update

ACTION = 'learning.reading_sync.queue'
RESOURCE = 'reading_sync_interval'
ACTIVE = {'QUEUED', 'RUNNING'}
LEASE_SECONDS = 240
MAX_ATTEMPTS = 3
POSTING_POLLS = 12
RECOVERY_DAYS = 35
RESULT_FIELDS = ('status', 'saved_rows', 'unmatched_rows', 'posted_entries', 'posted_points',
                 'posting_completed', 'empty_report', 'error_code')


def _operator(actor, class_id, *, write=False):
    if os.getenv('READING_SYNC_ENABLED', '').lower() != 'true':
        raise ValueError('云端读书同步尚未启用')
    user = sources._principal(actor, 'DAILY_READING', write=write)
    if 'plans:credit_settlement_post' not in user['permissions']:
        raise PermissionError('当前账号没有读书学分入账权限')
    permissions = ('members:read', 'plans:credit_settlement_manage', 'plans:credit_settlement_preview',
                   'plans:credit_activity_fact_manage', 'plans:credit_settlement_post')
    if not set(permissions) <= set(user['permissions']) or not sources._has_scope(actor, class_id, permissions):
        raise PermissionError('班级不在读书同步授权范围内')
    _, mapping = sync.configuration()
    if class_id not in mapping:
        raise ValueError('本班尚未配置学习平台官网同步')
    return mapping[class_id]


def _latest(connection, action, class_id, start, end, *, lock=False):
    clause = ' FOR UPDATE' if lock and not isinstance(connection, sqlite3.Connection) else ''
    row = execute(connection, 'SELECT after_json FROM audit_logs WHERE action=? AND resource_type=? '
                  'AND resource_id=? AND org_unit_id=? ORDER BY id DESC LIMIT 1' + clause,
                  (action, RESOURCE, sync.receipt_key(class_id, start, end), class_id)).fetchone()
    return json.loads(row['after_json']) if row else None


def _save(connection, task, actor=None):
    write_audit(connection, actor_user_id=actor, action=ACTION, resource_type=RESOURCE,
                resource_id=sync.receipt_key(task['class_id'], task['start'], task['end']),
                org_unit_id=task['class_id'], purpose='每周读书来源同步及入账结果核验', after=task)


def _public(task):
    if not task:
        return {'status': 'MISSING'}
    return {key: task[key] for key in (*RESULT_FIELDS, 'updated_at') if key in task}


def request(actor, class_id, start, end):
    _operator(actor, class_id, write=True)
    sync.validate_interval(start, end)
    with transaction() as c:
        _lock_class_for_update(c, class_id)
        existing = _latest(c, ACTION, class_id, start, end, lock=True)
        if existing and existing['status'] in ACTIVE:
            return _public(existing)
        return _public(_create(c, actor, class_id, start, end, 'manual'))


def status(actor, class_id, start, end):
    _operator(actor, class_id)
    first, last = sync.validate_interval(start, end)
    c = connect()
    try:
        job = _latest(c, ACTION, class_id, start, end)
        if job and job['status'] in ACTIVE:
            return _public(job)
        machine = _latest(c, 'learning.reading_sync.machine', class_id, start, end)
        if not machine:
            monday = first - timedelta(days=first.weekday())
            sunday = monday + timedelta(days=6)
            segment_start = max(monday, first.replace(day=1))
            segment_end = min(sunday, last.replace(day=monthrange(last.year, last.month)[1]))
            machine = _latest(c, 'learning.reading_sync.machine', class_id, str(segment_start), str(segment_end))
        if job and (job['status'] != 'FAILED' or time.time() - job['updated_at'] < 300):
            return _public(job)
        if machine and machine.get('import_id'):
            _, mappings = sync.configuration()
            machine = sync.status(class_id, mappings[class_id]['source_meeting_id'],
                                  machine['period_start'], machine['period_end'], machine['import_id'])
        return _public({**machine, 'status': _classify(machine)} if machine else job)
    finally:
        c.close()


def _create(c, actor, class_id, start, end, trigger):
    item = dict(class_id=class_id, start=start, end=end, job_id=uuid4().hex,
                actor=actor, trigger=trigger, status='QUEUED', attempts=0, polls=0, updated_at=time.time())
    _save(c, item, actor)
    return item


def _classify(result):
    status = result.get('status')
    if status in {'SUCCESS', 'PARTIAL_PENDING_IDENTITY'} and not (
        result.get('posting_completed') or result.get('source_only')
    ):
        return 'POSTING_PENDING'
    return status


def claim():
    sources.credits._write_allowed()
    machine, mapping = sync.configuration()
    # Keep manual and recovery queue claims serial. Only the class row lock
    # for this short claim transaction is shared and no network I/O runs here.
    with transaction() as c:
        _lock_class_for_update(c, next(iter(mapping)))
        rows = execute(c, 'SELECT a.after_json FROM audit_logs a JOIN ('
                       'SELECT resource_id, MAX(id) AS id FROM audit_logs WHERE action=? AND resource_type=? '
                       'GROUP BY resource_id) recent ON recent.id=a.id ORDER BY a.id',
                       (ACTION, RESOURCE)).fetchall()
        tasks = [json.loads(row['after_json']) for row in rows]
        if any(task['status'] == 'RUNNING' and time.time() - task['updated_at'] < LEASE_SECONDS for task in tasks):
            return None
        tasks.sort(key=lambda task: task['trigger'] != 'manual')
        for task in tasks:
            class_id, start, end = (task[key] for key in ('class_id', 'start', 'end'))
            if class_id not in mapping or task['status'] not in ACTIVE:
                continue
            _lock_class_for_update(c, class_id)
            if _latest(c, ACTION, class_id, start, end, lock=True) != task:
                continue
            if task['trigger'] == 'manual':
                try:
                    _operator(task['actor'], class_id)
                except (PermissionError, ValueError):
                    _save(c, {**task, 'status': 'NEEDS_REVIEW', 'error_code': 'REQUESTER_SCOPE_CHANGED',
                              'updated_at': time.time()}, machine)
                    continue
            source_meeting_id = mapping[class_id]['source_meeting_id']
            try:
                sync.scope(class_id, source_meeting_id)
            except PermissionError:
                _save(c, {**task, 'status': 'NEEDS_REVIEW', 'error_code': 'MACHINE_SCOPE_CHANGED',
                          'updated_at': time.time()}, machine)
                continue
            if task['attempts'] >= MAX_ATTEMPTS or task['polls'] >= POSTING_POLLS:
                _save(c, {**task, 'status': 'NEEDS_REVIEW' if task.get('import_id') else 'FAILED',
                          'error_code': 'RETRY_LIMIT_REACHED', 'updated_at': time.time()}, machine)
                continue
            task.update(status='RUNNING', lease=uuid4().hex, updated_at=time.time())
            if task.get('import_id'):
                task['polls'] += 1
            else:
                task['attempts'] += 1
            _save(c, task, machine)
            return {**{k: task.get(k) for k in ('class_id', 'start', 'end', 'job_id', 'lease', 'import_id', 'file_sha256')},
                    'source_meeting_id': source_meeting_id}
        return None


def finish(class_id, start, end, job_id, lease, result):
    sources.credits._write_allowed()
    machine, _ = sync.configuration()
    sync.validate_interval(start, end)
    with transaction() as c:
        _lock_class_for_update(c, class_id)
        task = _latest(c, ACTION, class_id, start, end, lock=True)
        if not task or task['status'] != 'RUNNING' or task['job_id'] != job_id or task['lease'] != lease:
            return {'accepted': False}
        state = _classify(result)
        if state == 'RETRY':
            state = 'QUEUED' if task['attempts'] < MAX_ATTEMPTS and task['polls'] < POSTING_POLLS else (
                'NEEDS_REVIEW' if task.get('import_id') else 'FAILED')
        elif state in {'POSTING_PENDING', 'SOURCE_SAVED_POSTING_NOT_CREATED'}:
            state = 'QUEUED' if task['polls'] < POSTING_POLLS else 'NEEDS_REVIEW'
        task.update({key: value for key, value in result.items() if value is not None})
        task.update(status=state, updated_at=time.time())
        _save(c, task, machine)
        return {**_public(task), 'accepted': True}


def enqueue_recovery(intervals):
    """Recover missing and failed scheduled intervals without touching review items."""
    sources.credits._write_allowed()
    machine, mapping = sync.configuration()
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    earliest = max(date(2026, 10, 1), today - timedelta(days=RECOVERY_DAYS))
    due = []
    for interval in intervals:
        start, end = interval['start'], interval['end']
        if start < earliest.isoformat():
            continue
        sync.validate_interval(start, end, today)
        due.extend((class_id, start, end) for class_id in mapping)
    if not due:
        return {'queued': 0}
    keys = {sync.receipt_key(*item): item for item in due}
    c = connect()
    try:
        marks = ','.join('?' for _ in keys)
        rows = execute(c, 'SELECT a.resource_id, a.action, a.after_json FROM audit_logs a JOIN ('
                       'SELECT MAX(id) AS id FROM audit_logs WHERE action IN (?,?) AND resource_type=? '
                       'AND resource_id IN (' + marks + ') GROUP BY action, resource_id) recent ON recent.id=a.id',
                       ('learning.reading_sync.machine', ACTION, RESOURCE, *keys)).fetchall()
    finally:
        c.close()
    states = {(row['action'], row['resource_id']): json.loads(row['after_json']) for row in rows}
    queued_before = lambda key: states.get((ACTION, key), {}).get('updated_at', 0)
    queued = 0
    for key in sorted(keys, key=queued_before):
        class_id, start, end = keys[key]
        prior = states.get(('learning.reading_sync.machine', key))
        job = states.get((ACTION, key))
        if prior and prior.get('status') != 'FAILED':
            continue
        if job and (job['status'] != 'FAILED' or time.time() - job['updated_at'] < 86400):
            continue
        with transaction() as c:
            _lock_class_for_update(c, class_id)
            latest = _latest(c, 'learning.reading_sync.machine', class_id, start, end)
            job = _latest(c, ACTION, class_id, start, end, lock=True)
            if latest != prior or (job and (job['status'] != 'FAILED' or time.time() - job['updated_at'] < 86400)):
                continue
            _create(c, machine, class_id, start, end, 'recovery')
            queued += 1
        if queued == 12:
            break
    return {'queued': queued}
