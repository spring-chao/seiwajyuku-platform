"""Add-only settlement for reviewed meeting updates."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from app.db import execute


def proposals(connection, session, entries):
    """Only restore credits lost to legacy resubmission deductions.

    New awards and duplicates already use the global cycle/course keys.
    Removed attendees and courses never produce a settlement proposal.
    """
    from app.services import learning_credits as credits

    if session['status'] != 'SUBMITTED':
        return entries

    result = []
    for item in entries:
        base = item.get('existing_entry')
        if not base or not item['eligible'] or base['status'] != 'POSTED':
            result.append(item)
            continue
        base_key = item['idempotency_key']
        if (base['class_org_unit_id']!=session['class_org_unit_id']
                or base['credit_category']!=credits.STANDARD_LEARNING
                or base['source_type'] not in {'STUDY_MEETING_ATTENDANCE','STUDY_MEETING_COURSE'}
                or base['credit_type'] not in {credits.GROUP_MEETING_ATTENDANCE,credits.COURSE_COMPLETION}
                or Decimal(str(base['points']))<0):
            raise credits.LearningCreditError('原学分事实与学习会不一致，请在结算工作台核对')
        desired = Decimal(str(base['points']))
        digest = hashlib.sha256(base_key.encode()).hexdigest()
        adjustment_key = f"SMR:{session['id']}:{digest}"
        history = execute(
            connection,
            "SELECT idempotency_key, points FROM learning_credit_entries "
            "WHERE member_id=? AND idempotency_key LIKE ? AND status='POSTED'",
            (base['member_id'], f'SMR:%:{digest}'),
        ).fetchall()
        net = desired + sum(Decimal(str(row['points'])) for row in history)
        amount = desired - net
        done = next((row for row in history if row['idempotency_key'] == adjustment_key), None)
        if done and Decimal(str(done['points'])) > 0:
            done = credits._existing_entry(connection, adjustment_key)
        elif done or amount <= 0 or amount > desired:
            result.append(item)
            continue
        snapshot=json.loads(base['rule_snapshot_json'])
        basis={'base_key':base_key,'base_entry_id':int(base['id']),'session_id':int(session['id']),
               'previous_net':str(net),'desired_points':str(desired),'difference_points':str(amount)}
        snapshot={**snapshot,'resubmission_adjustment':basis}
        if done:
            snapshot=json.loads(done['rule_snapshot_json'])
            basis=snapshot['resubmission_adjustment']
            amount=Decimal(str(done['points']))
        result.append({**item,'source_id':str(done['source_id']) if done else str(item['source_id']),
            'points':float(amount),'rule_snapshot':snapshot,'idempotency_key':adjustment_key,
            'adjustment_basis':basis,'existing_entry':done,
            'eligible':True,'postable':not bool(done),
            'status':'SKIPPED_DUPLICATE' if done else 'READY',
            'reasons':['本次补记已入账' if done else '补记此前重提时扣回的学分']})
    return result
