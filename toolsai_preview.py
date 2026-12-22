"""Offline model only. No network, tokens, bot methods, service writes, or release hooks."""
from dataclasses import dataclass, replace
from enum import Enum
from datetime import datetime
from zoneinfo import ZoneInfo

class Kind(str, Enum):
    PLAN_CODE = 'plan_code'
    PLAN_LINK = 'plan_link'
    GROUP_LINK = 'group_link'
    PLAN_OFFER = 'plan_offer'

class Action(str, Enum):
    SERVER_RESTART = 'server_restart'
    SERVER_STOP = 'server_stop'
    SERVER_START = 'server_start'
    BOT_RESTART = 'bot_restart'
    BOT_STOP = 'bot_stop'
    BOT_START = 'bot_start'
    MAINTENANCE_ENTER = 'maintenance_enter'
    MAINTENANCE_EXIT = 'maintenance_exit'
    MIGRATION = 'migration'

class Audience(str, Enum):
    ELIGIBLE_BOT_DMS = 'eligible_bot_dms'
    APPROVED_GROUPS = 'approved_groups'

PRESETS = (3, 5, 10, 20, 30, 60, 120, 180, 240, 300)
DEFAULT_REASON = ('إصلاحات روتينية', 'Routine fixes')
_LABELS = {
    Action.SERVER_RESTART: ('إعادة تشغيل الخادم', 'Server restart'),
    Action.SERVER_STOP: ('إيقاف الخادم', 'Server stop'),
    Action.SERVER_START: ('تشغيل الخادم', 'Server start'),
    Action.BOT_RESTART: ('إعادة تشغيل البوت', 'Bot restart'),
    Action.BOT_STOP: ('إيقاف البوت', 'Bot stop'),
    Action.BOT_START: ('تشغيل البوت', 'Bot start'),
    Action.MAINTENANCE_ENTER: ('تفعيل وضع الصيانة', 'Start of maintenance mode'),
    Action.MAINTENANCE_EXIT: ('إنهاء وضع الصيانة', 'End of maintenance mode'),
    Action.MIGRATION: ('نقل الخدمة إلى خادم جديد', 'Server migration'),
}

@dataclass(frozen=True)
class Promotion:
    kind: Kind
    code: str = ''
    link: str = ''
    plan: str = ''
    access_seconds: int = 0
    max_uses: int = 0
    group_title: str = ''
    group_id: int = 0

    def text(self) -> str:
        if self.kind == Kind.PLAN_OFFER:
            if self.plan not in ('Plus', 'Pro') or self.access_seconds <= 0:
                raise ValueError('review the offer details first')
            return f'عرض Tools AI: اشتراك {self.plan} لمدة {duration(self.access_seconds)} من وقت التفعيل. راجع تفاصيل العرض داخل البوت.'
        if self.kind == Kind.GROUP_LINK:
            if not self.group_title.strip() or not self.link.strip():
                raise ValueError('group and link required')
            return f'رابط الانضمام إلى مجموعة «{self.group_title}»: {self.link}\nالرابط لا يفعّل اشتراك Plus أو Pro.'
        if self.kind not in (Kind.PLAN_CODE, Kind.PLAN_LINK) or self.plan not in ('Plus', 'Pro') or not 1 <= self.max_uses <= 100 or self.access_seconds <= 0:
            raise ValueError('invalid plan promotion')
        if self.kind == Kind.PLAN_CODE and not self.code.strip():
            raise ValueError('code required')
        if self.kind == Kind.PLAN_LINK and not self.link.strip():
            raise ValueError('link required')
        label, value = ('انسخ الكود', self.code) if self.kind == Kind.PLAN_CODE else ('افتح رابط التفعيل في البوت', self.link)
        return (f'عرض Tools AI: اشتراك {self.plan} لمدة {duration(self.access_seconds)} من وقت التفعيل.\n'
                f'الحد الأقصى للعرض: {self.max_uses} عمليات تفعيل إجمالًا.\n{label}: {value}')


def duration(seconds: int) -> str:
    parts=[]
    for divisor, label in ((86400,'يوم'),(3600,'ساعة'),(60,'دقيقة'),(1,'ثانية')):
        q, seconds=divmod(seconds,divisor)
        if q: parts.append(f'{q} {label}')
    return ' و'.join(parts) or '0 ثانية'


@dataclass(frozen=True)
class Notice:
    action: Action
    lead_seconds: int
    audience: frozenset[Audience]
    approved_groups: frozenset[int] = frozenset()
    reason_ar: str = ''
    reason_en: str = ''

    def validate(self) -> None:
        if self.action not in _LABELS or self.lead_seconds not in PRESETS or not self.audience or not self.audience <= frozenset(Audience):
            raise ValueError('explicit action, preset and audience required')
        if (Audience.APPROVED_GROUPS in self.audience) != bool(self.approved_groups) or any(i >= 0 for i in self.approved_groups):
            raise ValueError('explicit group allowlist required')
        entries = tuple(s.strip() for s in (self.reason_ar,self.reason_en))
        if max(map(len,entries))>240 or bool(entries[0]) != bool(entries[1]):
            raise ValueError('review both language versions of a custom reason')

    def initial_text(self, due_at: int) -> str:
        self.validate()
        ar,en=_LABELS[self.action]
        ar_reason,en_reason=(self.reason_ar.strip(),self.reason_en.strip()) if self.reason_ar.strip() else DEFAULT_REASON
        stamp=datetime.fromtimestamp(due_at,ZoneInfo('Asia/Riyadh')).strftime('%Y-%m-%d %H:%M:%S')
        return (f'Tools AI: موعد {ar}: {stamp} بتوقيت الرياض.\nمهلة التنبيه المطلوبة: {duration(self.lead_seconds)} على الأقل.\nالسبب: {ar_reason}.\n\n'
                f'Tools AI: {en} target time: {stamp} Riyadh time.\nRequired advance notice: at least {self.lead_seconds} seconds.\nReason: {en_reason}.')

    def text(self, remaining: int, due_at: int | None = None) -> str:
        self.validate()
        ar, en = _LABELS[self.action]
        reason = (self.reason_ar.strip(), self.reason_en.strip()) if self.reason_ar.strip() else DEFAULT_REASON
        if not 0 <= remaining <= self.lead_seconds:
            raise ValueError('countdown out of range')
        ar_due = en_due = ''
        if due_at is not None:
            stamp = datetime.fromtimestamp(due_at, ZoneInfo('Asia/Riyadh')).strftime('%Y-%m-%d %H:%M:%S')
            ar_due = f'\nالموعد المستهدف بتوقيت الرياض: {stamp}.'
            en_due = f'\nTarget time (Riyadh): {stamp}.'
        if remaining:
            return (f'تنبيه Tools AI: {ar} بعد نحو {duration(remaining)}.\nالسبب: {reason[0]}.{ar_due}\n\n'
                    f'Tools AI notice: {en} in about {remaining} seconds.\nReason: {reason[1]}.{en_due}')
        return (f'Tools AI: حان الموعد المقرر لـ{ar}. لم نتأكد من اكتمال الإجراء بعد.\nالسبب: {reason[0]}.\n\n'
                f'Tools AI: Scheduled time for {en.lower()}. Completion has not been confirmed.\nReason: {reason[1]}.')


@dataclass(frozen=True)
class Countdown:
    notice: Notice
    acknowledged_at: int
    last_tick: int
    finalized: bool = False

    @classmethod
    def after_notices(cls, n: Notice, *, all_required_acknowledged: bool, ack_at: int, revision_approved: bool):
        n.validate()
        if not revision_approved or not all_required_acknowledged:
            raise ValueError('current preview must be approved and notices acknowledged first')
        return cls(n, ack_at, ack_at)

    def tick(self, now: int):
        """Returns a possible edit to the same message and a due-review signal, never an action."""
        due=self.acknowledged_at+self.notice.lead_seconds
        if self.finalized or now < self.last_tick or (now < due and now-self.last_tick < 10):
            return self, None, False
        if now >= due:
            return replace(self,last_tick=now,finalized=True), self.notice.text(0, due), True
        return replace(self,last_tick=now), self.notice.text(due-now, due), False
