"""Shared permission checks and Telegram group moderation notices."""
import logging
import config as C
import db

log = logging.getLogger(__name__)
ADMIN = {'administrator', 'creator'}

# The rights the panel distinguishes, with Arabic labels for error messages.
RIGHT_NAMES_AR = {
    'can_restrict_members': 'حظر أو تقييد الأعضاء',
    'can_delete_messages': 'حذف الرسائل',
    'can_change_info': 'تغيير معلومات المجموعة',
    'can_pin_messages': 'تثبيت الرسائل',
    'can_invite_users': 'دعوة المستخدمين',
}
RIGHT_KEYS = tuple(RIGHT_NAMES_AR)

class GroupError(Exception):
    pass

class GroupPermissionError(GroupError):
    pass

def right_name(right):
    return RIGHT_NAMES_AR.get(right, right or '')

def member_snapshot(m):
    """(status, rights) for a ChatMember; a creator counts as having every right."""
    status = getattr(m, 'status', '') or ''
    if status == 'creator':
        return status, {k: True for k in RIGHT_KEYS}
    if status == 'administrator':
        return status, {k: bool(getattr(m, k, False)) for k in RIGHT_KEYS}
    return status, {}

async def operator_snapshot(bot, cid, actor=None):
    actor = C.OWNER_ID if actor is None else actor
    if not actor:
        raise GroupError('تعذر التحقق من مشرف المجموعة')
    return member_snapshot(await bot.get_chat_member(cid, actor))

async def bot_snapshot(bot, cid):
    return member_snapshot(await bot.get_chat_member(cid, (await bot.get_me()).id))

async def check(bot, cid, actor=None, right=None, actor_right=None):
    """Verify the operator's right (actor_right) and the bot's right (right); the
    error names which side failed and exactly which right is missing."""
    actor = C.OWNER_ID if actor is None else actor
    if not actor:
        raise GroupError('تعذر التحقق من مشرف المجموعة')
    chat = await bot.get_chat(cid)
    if chat.type not in ('group', 'supergroup'):
        raise GroupError('هذا الخيار للمجموعات فقط')
    try:
        status, rights = await operator_snapshot(bot, cid, actor)
    except Exception as e:
        raise GroupError('تعذر التحقق من صلاحيات حسابك في تيليجرام. أعد المحاولة') from e
    if status not in ADMIN:
        raise GroupPermissionError('حسابك في تيليجرام ليس مشرفًا في هذه المجموعة. اطلب من مالك المجموعة ترقيتك إلى مشرف ثم أعد المحاولة')
    if actor_right and not rights.get(actor_right, False):
        raise GroupPermissionError(f'حسابك يحتاج صلاحية «{right_name(actor_right)}» في المجموعة لهذا الإجراء')
    await bot_check(bot, cid, right)
    return chat

async def bot_check(bot, cid, right=None):
    try:
        bm = await bot.get_chat_member(cid, (await bot.get_me()).id)
    except Exception as e:
        raise GroupError('تعذر التحقق من صلاحيات البوت في تيليجرام. أعد المحاولة') from e
    status = bm.status
    if status not in ADMIN:
        raise GroupError('البوت ليس مشرفًا في هذه المجموعة. ارفع البوت مشرفًا ثم أعد المحاولة')
    if right and not getattr(bm, right, False):
        raise GroupError(f'البوت يحتاج صلاحية «{right_name(right)}» لهذا الإجراء')

async def welcome(bot, cid, users):
    settings = db.get_gset(cid)
    if not settings['welcome_on'] or not users:
        return
    await bot_check(bot, cid)
    names = '، '.join(label(u.full_name, 100) for u in users)[:1000]
    rules = settings['welcome_text']
    text = f'أهلًا بك في المجموعة، {names}!'
    if rules:
        text += f'\n\nقوانين المجموعة:\n{rules}'
    return await bot.send_message(cid, text, disable_web_page_preview=True)

def label(text, limit):
    return ' '.join(text.split())[:limit]

async def moderate(bot, cid, uid, action, reason='', actor=None):
    ban = action == 'ban'
    await check(bot, cid, actor, 'can_restrict_members' if ban else 'can_delete_messages', 'can_restrict_members')
    target = await bot.get_chat_member(cid, uid)
    return await apply_moderation(bot, cid, uid, action, reason, target)

async def apply_moderation(bot, cid, uid, action, reason, target):
    """Called only by the two entry points after their independent authority checks."""
    ban = action == 'ban'
    if target.status in ADMIN or target.user.is_bot:
        raise GroupError('لا يمكن تنفيذ هذا الإجراء على مشرف أو بوت')
    if ban:
        if target.status == 'kicked' or not await bot.ban_chat_member(cid, uid):
            raise GroupError('لم يُحظر العضو من جديد')
    else:
        if target.status not in ('member', 'restricted') or (target.status == 'restricted' and not target.is_member):
            raise GroupError('العضو ليس في المجموعة')
        if not db.mute(cid, uid, True):
            raise GroupError('العضو مكتوم بالفعل')
    if not db.get_gset(cid)['modlog_on']:
        return 'off'
    u = target.user
    name = label(u.full_name, 150) or str(uid)
    handle = f'@{u.username}' if u.username else 'لا يوجد'
    action_ar = 'حظر' if ban else 'كتم'
    reason = label(reason, 300)
    why = f'السبب: {reason}' if reason else 'بدون سبب مذكور.'
    notice = f'تم {action_ar} العضو {name}\nالمعرّف: {handle}\nرقم العضو: {uid}\n{why}'
    try:
        await bot.send_message(cid, notice, disable_web_page_preview=True)
        return 'sent'
    except Exception:
        log.exception('Moderation notice failed after action')
        return 'failed'
