import logging
import random
from google import genai
from google.genai import types
from google.genai.errors import APIError

from config import Config
from prompts import SYSTEM_PROMPT, wrap_user_message
from security_filter import SecurityFilter
from memes import get_relevant_memes
# 固定对暗号词库：命中时直接秒回，不消耗 API 额度，也不怕 AI 自由发挥跑偏
EXACT_CALL_RESPONSE = {
    "67": ["6767", "6767 领域展开", "67~"],
    "6767": ["67", "676767"],
    "six seven": ["67", "6767"],
    "6 7": ["67", "6767"]
}
logging.basicConfig(
    filename="bot_error.log",
    level=logging.ERROR,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8",
)


class GeminiChatBot:
    def __init__(self, max_turns_per_session: int = 20, use_ai_reject: bool = True):
        """
        use_ai_reject:
            True  -> 觸發過濾時由 Gemini 依據「脫敏事件」現場即興吐槽（不傳入原話，安全且花樣多）
            False -> 直接從本地隨機詞庫抽選回覆（0 延遲、省額度）
        """
        self.filter = SecurityFilter(max_length=Config.MAX_INPUT_LENGTH)
        self.client = genai.Client(api_key=Config.get_api_key())
        self.max_turns = max_turns_per_session
        self.use_ai_reject = use_ai_reject

        self.sessions = {}
        self.turn_counts = {}

        self.safety_settings = [
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
                threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
            ),
            types.SafetySetting(
                category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
                threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
            ),
        ]

    def _get_or_create_session(self, session_id: str):
        if (
            session_id not in self.sessions
            or self.turn_counts.get(session_id, 0) >= self.max_turns
        ):
            self.sessions[session_id] = self.client.chats.create(
                model=Config.MODEL_NAME,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    safety_settings=self.safety_settings,
                    temperature=0.95,
                    max_output_tokens=1024,
                ),
            )
            self.turn_counts[session_id] = 0
        return self.sessions[session_id]

    def _generate_dynamic_reject(self, reason: str, fallback: str) -> str:
        """
        不傳入用戶原始違規文字，只傳送安全事件描述，
        以無狀態單次呼叫讓 Gemini 現場即興生成一句吐槽（不污染群聊記憶）。
        """
        scenario = self.filter.get_ai_reject_scenario(reason)
        if not scenario:
            return fallback

        prompt = (
            f"【触发事件】{scenario}\n"
            "【要求】严格保持你的人设，用简体中文和中国大陆日常群聊口吻，"
            "即兴生成1~2句自然不重复的吐槽，不要解释规则。"
        )

        try:
            response = self.client.models.generate_content(
                model=Config.MODEL_NAME,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    safety_settings=self.safety_settings,
                    temperature=1.0,  # 調高創意度，讓每次即興回覆都不一樣
                    max_output_tokens=256,
                ),
            )
            if response and response.text:
                return self.filter.sanitize_output(response.text)
        except Exception as e:
            safe_err = self.filter.redact_secrets(e)
            logging.error(f"动态拒答生成失败 [{reason}]: {safe_err}")

        # 若 API 偶發異常，無縫退回本地隨機語錄
        return fallback

    def ask(self, user_text: str, session_id: str = "default") -> str:
        # 第一關：輸入過濾
        is_safe, result, block_reason = self.filter.sanitize_input(user_text)
        # 命中固定对暗号时，直接随机抽取回复，不走 API
        if result.strip() in EXACT_CALL_RESPONSE:
            return random.choice(EXACT_CALL_RESPONSE[result.strip()])
        if not is_safe:
            if self.use_ai_reject and block_reason:
                return self._generate_dynamic_reject(block_reason, fallback=result)
            return result

        # 第二關：正常對話進入對應群組的記憶 Session
        # 在 ask() 方法中替換原本的 wrapped_prompt = wrap_user_message(result)：
        meme_hint = get_relevant_memes(result)
        wrapped_prompt = wrap_user_message(result, meme_hint)
        chat = self._get_or_create_session(session_id)

        try:
            response = chat.send_message(wrapped_prompt)
            self.turn_counts[session_id] += 1

            if not response or not response.text:
                finish_reason = "UNKNOWN"
                if response and response.candidates:
                    fr = response.candidates[0].finish_reason
                    finish_reason = getattr(fr, "name", str(fr))

                print(f"[Debug] 模型回傳空內容，實際原因：{finish_reason}")
                logging.error(f"空回覆 [{session_id}] finish_reason={finish_reason}")

                if "MAX_TOKENS" in finish_reason:
                    return random.choice([
                        "你再说一遍？",
                        "没看懂",
                    ])
                if "SAFETY" in finish_reason or "PROHIBITED" in finish_reason:
                    return random.choice([
                        "我要找王警卫赔了你。",
                        "6767。",
                        "你敢说我不敢听。",
                    ])
                return random.choice([
                    "脑机卡了。",
                    "再说一次呗。",
                ])

            return self.filter.sanitize_output(response.text)

        except APIError as e:
            safe_err = self.filter.redact_secrets(e)
            logging.error(f"Gemini API 错误 [{session_id}]: {safe_err}")
            return random.choice([
                "我网卡了！",
                "米帮帮。",
                "我鼠了"
            ])

        except Exception as e:
            safe_err = self.filter.redact_secrets(e)
            logging.error(f"系统未预期错误 [{session_id}]: {safe_err}")
            return random.choice([
                "死机了，都怪你。",
                "电脑爆炸了。",
                "靠"
            ])
