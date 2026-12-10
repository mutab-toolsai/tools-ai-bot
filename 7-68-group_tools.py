"""Shared permission checks and Telegram group moderation notices."""
import logging
import config as C
import db

log = logging.getLogger(__name__)
ADMIN = {'administrator', 'creator'}

class GroupError(Exception):
    pass

class GroupPermissionError(GroupError):
    pass

async def check(bot, cid, actor=None, right=None, actor_right=None):
    actor = C.OWNER_ID if actor is None else actor
    if not actor:
        raise GroupError('تعذر التحقق من مشرف المجموعة')
    chat = await bot.get_chat(cid)
    if chat.type not in ('group', 'supergroup'):
        raise GroupError('هذا الخيار للمجموعات فقط')
    own = await bot.get_chat_member(cid, actor)
    if own.status not in ADMIN or (actor_right and own.status != 'creator' and not getattr(own, actor_right, False)):
        raise GroupPermissionError('ليس لديك صلاحية لهذا الإجراء في المجموعة')
    await bot_check(bot, cid, right)
    return chat

async def bot_check(bot, cid, right=None):
    bm = await bot.get_chat_member(cid, (await bot.get_me()).id)
    if bm.status not in ADMIN or (right and not getattr(bm, right, False)):
        raise GroupError('البوت يحتاج صلاحية الإشراف اللازمة لهذا الإجراء')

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
