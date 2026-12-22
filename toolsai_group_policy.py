from __future__ import annotations

# Dedicated policy for authenticated Android routes. In-group commands keep their
# separate actor-based check. Do not call this before panel authentication.

RIGHT_FOR = {
    'read_metadata': None, 'message': None, 'voice': None,
    'pin': 'can_pin_messages', 'unpin': 'can_pin_messages',
    'delete': 'can_delete_messages', 'mute': 'can_delete_messages',
    'unmute': 'can_delete_messages', 'ban': 'can_restrict_members',
    'unban': 'can_restrict_members', 'invite': 'can_invite_users',
    'title': 'can_change_info', 'description': 'can_change_info',
    'settings': 'can_change_info',
}

class GroupDenied(Exception):
    pass

class PanelGroups:
    def __init__(self, bot, registered):
        self.bot = bot
        self.registered = registered

    async def check(self, cid: int, action: str):
        if type(cid) is not int or cid >= 0 or action not in RIGHT_FOR:
            raise GroupDenied('هذه العملية غير متاحة لهذه المجموعة')
        if not self.registered(cid):
            raise GroupDenied('المجموعة غير متاحة في اللوحة')
        try:
            chat = await self.bot.get_chat(cid)
            if chat.type not in ('group', 'supergroup') or int(chat.id) != cid:
                raise GroupDenied('هذه العملية متاحة للمجموعات فقط')
            me = await self.bot.get_me()
            member = await self.bot.get_chat_member(cid, me.id)
        except GroupDenied:
            raise
        except Exception as exc:
            raise GroupDenied('تعذر التحقق من صلاحيات البوت في المجموعة') from exc
        if member.status not in ('administrator', 'creator'):
            raise GroupDenied('البوت ليس مشرفًا في هذه المجموعة')
        right = RIGHT_FOR[action]
        if right and member.status != 'creator' and getattr(member, right, None) is not True:
            raise GroupDenied('صلاحيات البوت الحالية لا تسمح بهذا الإجراء')
        return chat

    async def safe_target(self, cid, uid, action):
        await self.check(cid, action)
        if type(uid) is not int or uid <= 0:
            raise GroupDenied('المستخدم غير صالح')
        try: member = await self.bot.get_chat_member(cid, uid)
        except Exception as exc:
            raise GroupDenied('تعذر التحقق من العضو') from exc
        if member.status in ('administrator','creator') or member.user.is_bot:
            raise GroupDenied('لا يمكن تنفيذ هذا الإجراء على مشرف أو بوت')
        if action in ('mute','ban') and not (member.status=='member' or (member.status=='restricted' and member.is_member)):
            raise GroupDenied('العضو ليس في المجموعة')
        return member
