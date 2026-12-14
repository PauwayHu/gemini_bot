import asyncio
import os
import time
from collections import defaultdict
from dotenv import load_dotenv
from nonebot import on_message
from nonebot.rule import to_me
from nonebot.adapters.onebot.v11 import (
    GroupMessageEvent,
    MessageSegment,
)

from ai_client import GeminiChatBot

load_dotenv()

# 讀取白名單（沒填寫時預設全部攔截，防止主號誤回陌生群）
_raw_groups = os.getenv("ALLOWED_GROUPS", "")
ALLOWED_GROUPS = {
    int(g.strip()) for g in _raw_groups.split(",") if g.strip().isdigit()
}
COOLDOWN_SECONDS = float(os.getenv("COOLDOWN_SECONDS", "8"))

if not ALLOWED_GROUPS:
    print("[警告] .env 中的 ALLOWED_GROUPS 為空，機器人目前不會回覆任何群組！")
else:
    print(f"[主號安全鎖已啟用] 僅放行群組：{ALLOWED_GROUPS}，冷卻：{COOLDOWN_SECONDS} 秒")

gemini_bot = GeminiChatBot(use_ai_reject=False)
session_locks = defaultdict(asyncio.Lock)
last_reply_time = defaultdict(float)

chat_handler = on_message(rule=to_me(), priority=10, block=True)


@chat_handler.handle()
async def handle_group_chat(event: GroupMessageEvent):
    # 參數限定為 GroupMessageEvent，NoneBot 會自動略過所有私聊訊息
    group_id = event.group_id

    # 第一關：群組白名單檢查
    if group_id not in ALLOWED_GROUPS:
        return

    # 第二關：冷卻時間檢查（冷卻中直接靜默，不發送任何訊息）
    now = time.monotonic()
    if now - last_reply_time[group_id] < COOLDOWN_SECONDS:
        return

    user_text = event.get_plaintext().strip()
    if not user_text:
        last_reply_time[group_id] = now
        await chat_handler.finish(
            MessageSegment.reply(event.message_id) + "啥呢"
        )

    session_id = f"group_{group_id}"

    async with session_locks[session_id]:
        # 排隊輪到時再確認一次冷卻，避免多人同時 @ 繞過冷卻
        now = time.monotonic()
        if now - last_reply_time[group_id] < COOLDOWN_SECONDS:
            return
        last_reply_time[group_id] = now

        reply_text = await asyncio.to_thread(
            gemini_bot.ask, user_text, session_id
        )

    await chat_handler.finish(
        MessageSegment.reply(event.message_id) + reply_text
    )
