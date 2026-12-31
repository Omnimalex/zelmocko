import asyncio

# Python 3.14 में Pyrogram के RuntimeError से बचने के लिए सबसे पहले event loop सेट करें
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from dotenv import load_dotenv
from pyrogram import Client, filters, enums
from pyrogram.types import Message
from pymongo import MongoClient
from g4f.client import Client as G4FClient
import g4f.Provider as g4f_providers

# लोकल टेस्टिंग के लिए .env फाइल लोड करें
load_dotenv()

# ================= Environment Variables =================
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MONGO_URL = os.getenv("MONGO_URL", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
LOG_GROUP_ID = int(os.getenv("LOG_GROUP_ID", "0"))  # सीखने वाले मैसेज सेव करने वाला Private Channel (-100...)
BOT_NAME = os.getenv("BOT_NAME", "Miss")
MIN_COUNT_TO_LEARN = int(os.getenv("MIN_COUNT_TO_LEARN", "2"))
PORT = int(os.getenv("PORT", "8080"))
G4F_API_KEY = os.getenv("G4F_API_KEY", "").strip()
G4F_BASE_URL = os.getenv("G4F_BASE_URL", "https://g4f.space/v1").strip()
# =========================================================

if not all([API_ID, API_HASH, BOT_TOKEN, MONGO_URL, OWNER_ID]):
    raise ValueError(
        "❌ कुछ Environment Variables गायब हैं! कृपया API_ID, API_HASH, BOT_TOKEN, MONGO_URL और OWNER_ID सेट करें।"
    )

app = Client("g4f_mongo_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

# https://g4f.space/v1 और API Key (अगर सेट हो) के साथ क्लाइंट बनाएँ
ai_client = G4FClient(
    base_url=G4F_BASE_URL,
    api_key=G4F_API_KEY if G4F_API_KEY else None
)


# g4f में मौजूद सभी working=True और बिना auth वाले फ्री प्रोवाइडर्स को अपने आप ढूँढें
def get_working_free_providers():
    free_list = []
    for name in dir(g4f_providers):
        provider = getattr(g4f_providers, name)
        if (
            isinstance(provider, type)
            and getattr(provider, "working", False) is True
            and getattr(provider, "needs_auth", False) is False
        ):
            free_list.append(provider)
    return free_list


FREE_PROVIDERS = get_working_free_providers()

# MongoDB कनेक्शन
mongo_client = MongoClient(MONGO_URL)
db = mongo_client["G4F_ChatBot_DB"]
chats_col = db["user_chats"]       # यूज़र की पर्सनल चैट हिस्ट्री के लिए
faq_col = db["learned_answers"]    # Channel व बार-बार पूछे गए सवालों की मेमोरी के लिए


# Render/होस्टिंग पर Port Open रखने के लिए हल्का वेब सर्वर
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(f"{BOT_NAME} Bot is running!".encode())

    def log_message(self, format, *args):
        return


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    server.serve_forever()


# टेक्स्ट को साफ करने का फंक्शन (ताकि "Hi", "hi!", "HI?" एक ही माना जाए)
def normalize_text(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r'[^\w\s]', '', text)
    return " ".join(text.split())


# मैसेज/रिप्लाई का Emotion (मूड) पहचानने का फंक्शन
def detect_emotion(text: str) -> str:
    t = text.lower()
    if any(w in t for w in ["❤️", "🥺", "🥰", "😘", "jaan", "pyar", "love", "cute", "miss u", "miss you", "baby", "sweet"]):
        return "Pyar ❤️"
    if any(w in t for w in ["😒", "kisi aur", "unhi se", "dusri", "dusre", "usse baat", "uska", "uski", "gf", "bf"]):
        return "Jalan 😒"
    if any(w in t for w in ["😤", "😡", "🤬", "gussa", "naraz", "chup", "hat", "bakwas", "nikal", "dafa"]):
        return "Gussa 😤"
    if any(w in t for w in ["🙄", "😏", "accha ji", "nahi bolti", "rehne do", "bhav", "jao", "hmph", "attitude"]):
        return "Nakhra 🙄"
    if any(w in t for w in ["😂", "🤣", "😅", "😄", "haha", "lol", "mast", "mazak", "funny"]):
        return "Hasi 😂"
    if any(w in t for w in ["😢", "😭", "💔", "sad", "dukhi", "rona", "bura", "akela", "sorry"]):
        return "Udaas 😢"
    return "Normal 🙂"


# किसी भी कमांड (/, !, #) या लिंक वाले मैसेज को पहचानकर ignore करने के लिए
def should_ignore_message(text: str) -> bool:
    if not text:
        return True
    t = text.strip()
    # अगर मैसेज की शुरुआत /, ! या # से हो
    if t.startswith(("/", "!", "#")):
        return True
    # अगर मैसेज में कोई भी लिंक हो (http, https, www, t.me, .com/.in/.net आदि)
    url_pattern = r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|\b\S+\.(com|in|org|net|xyz|co|io|me|gg|app)\b)"
    if re.search(url_pattern, t, flags=re.IGNORECASE):
        return True
    return False


# लगातार typing... दिखाने के लिए हेल्पर फंक्शन
async def keep_typing(client: Client, chat_id: int, stop_event: asyncio.Event):
    while not stop_event.is_set():
        try:
            await client.send_chat_action(chat_id, enums.ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            pass


# Channel के पोस्ट (नए या एडिट किए हुए) को parse करके मेमोरी में सेव करना
async def sync_channel_post(msg: Message):
    if not msg.text:
        return
    m_match = re.search(r"Message:\s*`?(.+?)`?\s*(?:\n|$)", msg.text, re.IGNORECASE)
    r_match = re.search(r"Reply:\s*`?(.+?)`?\s*(?:\n|$)", msg.text, re.IGNORECASE)
    e_match = re.search(r"Emotion:\s*(.+?)\s*(?:\n|$)", msg.text, re.IGNORECASE)
    if m_match and r_match:
        q_norm = normalize_text(m_match.group(1))
        ans = r_match.group(1).strip()
        emo = e_match.group(1).strip() if e_match else detect_emotion(ans)
        if q_norm and ans:
            faq_col.update_one(
                {"question": q_norm},
                {"$set": {"answer": ans, "emotion": emo, "count": MIN_COUNT_TO_LEARN, "source": "channel"}},
                upsert=True
            )


# Channel में नया पोस्ट आने पर तुरंत sync करें
@app.on_message(filters.channel)
async def channel_sync_handler(client: Client, message: Message):
    if LOG_GROUP_ID and message.chat.id == LOG_GROUP_ID:
        await sync_channel_post(message)


# Channel में कोई पुराना पोस्ट एडिट होने पर तुरंत update करें
@app.on_edited_message(filters.channel)
async def channel_edit_sync_handler(client: Client, message: Message):
    if LOG_GROUP_ID and message.chat.id == LOG_GROUP_ID:
        await sync_channel_post(message)


# पहले G4F_BASE_URL + G4F_API_KEY से, और फेल होने पर Auto-detected फ्री प्रोवाइडर्स से जवाब लाएँ
def ask_ai(messages):
    last_error = None

    # 1. पहले https://g4f.space/v1 (base_url) और API Key से ट्राई करें
    if G4F_API_KEY or G4F_BASE_URL:
        try:
            response = ai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=messages
            )
            content = response.choices[0].message.content
            if content and content.strip():
                return content.strip()
        except Exception as e:
            last_error = e

    # 2. अगर ऊपर वाला फेल हो जाए, तो ऑटो-डिटेक्ट किए गए फ्री प्रोवाइडर्स को बारी-बारी ट्राई करें
    for provider in FREE_PROVIDERS:
        try:
            response = ai_client.chat.completions.create(
                model="gpt-4o-mini",
                provider=provider,
                messages=messages
            )
            content = response.choices[0].message.content
            if content and content.strip():
                return content.strip()
        except Exception as e:
            last_error = e
            continue

    raise last_error or RuntimeError(
        "कोई भी प्रोवाइडर अभी जवाब नहीं दे रहा है। कृपया G4F_API_KEY चेक करें।"
    )


# MongoDB से यूज़र की पुरानी चैट निकालना (2-3 Words + Pyar/Nakhra/Gussa/Jalan)
def get_user_history(user_id: int, is_owner: bool):
    user_data = chats_col.find_one({"user_id": user_id})

    human_rule = (
        "Talk like a real, expressive girl texting on Telegram. "
        "NEVER say you are an AI, bot, or assistant. "
        "STRICT RULE: Always reply in ONLY 2 to 3 words maximum. Never write full sentences or paragraphs. "
        "Show a mix of sweetness (pyar), cute attitude (nakhra), playful anger (gussa), and cute jealousy (jalan). "
        "Examples: 'Haanji bolo 🥺', 'Jao nahi bolti 😤', 'Accha ji 😏', 'Kis se baat? 😒', 'Itni der? 🙄'. "
        "Reply in the exact same language as the user (Hinglish, Hindi, or English)."
    )

    if is_owner:
        system_prompt = (
            f"Your name is {BOT_NAME}. The person talking to you right now is your creator, Boss, and your absolute favorite person. "
            "Be extra caring, sweet, and attached to them, while still throwing cute nakhra, playfully getting jealous if they mention others, "
            "and showing cute anger if they don't give you attention. Call them Boss or Jaan/Owner naturally when it fits. "
            f"{human_rule}"
        )
    else:
        system_prompt = (
            f"Your name is {BOT_NAME}. You are just hanging out and chatting naturally in Telegram. "
            f"{human_rule}"
        )

    history = [{"role": "system", "content": system_prompt}]

    if user_data and "messages" in user_data:
        history.extend(user_data["messages"][-10:])

    return history


# यूज़र की पर्सनल हिस्ट्री सेव करना
def save_message(user_id: int, role: str, content: str):
    chats_col.update_one(
        {"user_id": user_id},
        {"$push": {"messages": {"role": role, "content": content}}},
        upsert=True
    )


# बार-बार पूछे गए या Channel से सीखे गए सवाल का जवाब चेक करना
def get_learned_answer(norm_question: str, is_owner: bool):
    if is_owner:
        return None
    doc = faq_col.find_one({"question": norm_question})
    if doc and doc.get("count", 0) >= MIN_COUNT_TO_LEARN and doc.get("answer"):
        return doc["answer"]
    return None


# सवाल की गिनती बढ़ाना और जवाब + emotion सेव करना
def record_and_learn(norm_question: str, answer: str):
    if len(norm_question) > 150 or len(norm_question) < 2:
        return

    emotion = detect_emotion(answer)
    faq_col.update_one(
        {"question": norm_question},
        {
            "$inc": {"count": 1},
            "$set": {"answer": answer, "emotion": emotion}
        },
        upsert=True
    )


# /start कमांड
@app.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    user_id = message.from_user.id
    if user_id == OWNER_ID:
        await message.reply_text(
            f"स्वागत है Boss **{message.from_user.first_name}**! 👑\n"
            f"मैं **{BOT_NAME}**, आपका पर्सनल बोट तैयार हूँ।\n\n"
            "**Owner कमांड्स:**\n"
            "• `/stats` - कुल यूज़र्स और सीखे हुए जवाब देखें\n"
            "• `/clearcache` - सीखे हुए पुराने जवाब साफ़ करें\n"
            "• `/clear` - अपनी चैट हिस्ट्री साफ़ करें"
        )
    else:
        await message.reply_text(
            f"Haanji **{message.from_user.first_name}** 🥺\n"
            f"Main **{BOT_NAME}** hoon. Bolo kya baat hai?"
        )


# /clear कमांड (सिर्फ Owner के लिए)
@app.on_message(filters.command("clear") & filters.private)
async def clear_cmd(client: Client, message: Message):
    if message.from_user.id != OWNER_ID:
        return await message.reply_text("❌ यह कमांड सिर्फ मेरे Owner के लिए है!")

    user_id = message.from_user.id
    chats_col.delete_one({"user_id": user_id})
    await message.reply_text("🗑️ आपकी पुरानी चैट हिस्ट्री MongoDB से डिलीट कर दी गई है!")


# /clearcache कमांड (सिर्फ Owner के लिए)
@app.on_message(filters.command("clearcache") & filters.private)
async def clear_cache_cmd(client: Client, message: Message):
    if message.from_user.id != OWNER_ID:
        return await message.reply_text("❌ यह कमांड सिर्फ मेरे Owner के लिए है!")

    deleted = faq_col.delete_many({})
    await message.reply_text(f"🧹 **कैश साफ़!** `{deleted.deleted_count}` सीखे हुए जवाब हटा दिए गए हैं।")


# /stats कमांड (सिर्फ Owner के लिए)
@app.on_message(filters.command("stats") & filters.private)
async def stats_cmd(client: Client, message: Message):
    if message.from_user.id != OWNER_ID:
        return await message.reply_text("❌ यह कमांड सिर्फ मेरे Owner के लिए है!")

    total_users = chats_col.count_documents({})
    learned_count = faq_col.count_documents({"count": {"$gte": MIN_COUNT_TO_LEARN}})
    channel_count = faq_col.count_documents({"source": "channel"})
    api_status = "सेट है ✅" if G4F_API_KEY else "सेट नहीं है ❌"
    log_status = f"`{LOG_GROUP_ID}` ✅" if LOG_GROUP_ID else "सेट नहीं है ❌"
    await message.reply_text(
        f"📊 **बोट स्टेटस:**\n"
        f"• कुल यूज़र्स (MongoDB): `{total_users}`\n"
        f"• कुल सीखे हुए जवाब: `{learned_count}`\n"
        f"• Channel से Sync किए गए जवाब: `{channel_count}`\n"
        f"• Log Channel ID: {log_status}\n"
        f"• Base URL: `{G4F_BASE_URL}`\n"
        f"• G4F API Key: `{api_status}`\n"
        f"• Auto-detected फ्री प्रोवाइडर्स: `{len(FREE_PROVIDERS)}`"
    )


# प्राइवेट और ग्रुप दोनों के मैसेज पर जवाब देने और खुद से सीखने के लिए
@app.on_message(filters.text & (filters.private | filters.group) & ~filters.command(["start", "clear", "clearcache", "stats"]))
async def chat_handler(client: Client, message: Message):
    if not message.from_user:
        return

    user_id = message.from_user.id
    user_text = message.text.strip()
    is_owner = (user_id == OWNER_ID)

    # 1. अगर यूज़र का मैसेज /, !, # से शुरू हो या उसमें कोई लिंक हो -> न सीखो, न जवाब दो
    if should_ignore_message(user_text):
        return

    # ग्रुप चैट में चेक करें (और LOG_GROUP_ID वाले चैनल में कुछ न करें)
    if LOG_GROUP_ID and message.chat.id == LOG_GROUP_ID:
        return

    if message.chat.type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        bot_info = await client.get_me()
        bot_username = (bot_info.username or "").lower()
        is_tagged = bool(bot_username and f"@{bot_username}" in user_text.lower())
        is_named = bool(BOT_NAME and re.search(rf"\b{re.escape(BOT_NAME.lower())}\b", user_text.lower()))

        # अगर यह मैसेज किसी दूसरे के मैसेज का Reply है
        if message.reply_to_message:
            replied_msg = message.reply_to_message
            replied_user = replied_msg.from_user
            is_reply_to_bot = bool(replied_user and replied_user.id == bot_info.id)

            # खुद से सीखना: तभी सीखो जब दोनों (Message और Reply) में न कमांड हो और न लिंक
            if (
                not is_reply_to_bot
                and replied_msg.text
                and replied_user
                and not replied_user.is_bot
                and not should_ignore_message(replied_msg.text)
                and not should_ignore_message(user_text)
            ):
                orig_q = normalize_text(replied_msg.text)
                human_reply = user_text
                if 2 <= len(orig_q) <= 100 and 1 <= len(human_reply.split()) <= 6:
                    emotion = detect_emotion(human_reply)

                    # MongoDB में सवाल + जवाब + emotion तुरंत सेव करें (count = MIN_COUNT_TO_LEARN ताकि तुरंत रिप्लाई दे सके)
                    faq_col.update_one(
                        {"question": orig_q},
                        {
                            "$set": {
                                "answer": human_reply,
                                "emotion": emotion,
                                "count": MIN_COUNT_TO_LEARN,
                                "source": "channel"
                            }
                        },
                        upsert=True
                    )

                    # LOG_GROUP_ID (Private Channel) में emotion के साथ कॉपी करके भेजें
                    if LOG_GROUP_ID:
                        try:
                            await client.send_message(
                                LOG_GROUP_ID,
                                f"🧠 **New Reply Learned!**\n"
                                f"📩 **Message:** `{replied_msg.text}`\n"
                                f"💬 **Reply:** `{human_reply}`\n"
                                f"🎭 **Emotion:** {emotion}"
                            )
                        except Exception:
                            pass

            # अगर किसी और के मैसेज पर Reply है, और न टैग किया हो न "Miss" लिखा हो -> तो चुप रहें
            if not is_reply_to_bot and not is_tagged and not is_named:
                return

        if bot_username:
            user_text = re.sub(rf"@{re.escape(bot_username)}", "", user_text, flags=re.IGNORECASE).strip()
        if not user_text:
            user_text = "hi"

    norm_q = normalize_text(user_text)

    # 1. पहले चेक करें कि क्या बोट को यह सवाल (Channel / MongoDB से) पहले से याद है?
    cached_reply = get_learned_answer(norm_q, is_owner)
    if cached_reply:
        await client.send_chat_action(message.chat.id, enums.ChatAction.TYPING)
        await asyncio.sleep(0.5)
        faq_col.update_one({"question": norm_q}, {"$inc": {"count": 1}})
        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", cached_reply)
        return await message.reply_text(cached_reply, quote=True, reply_to_message_id=message.id)

    # 2. अगर याद नहीं है, तो लगातार typing... दिखाएँ और एक ही सिंगल जवाब भेजें
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(client, message.chat.id, stop_typing))

    try:
        messages = get_user_history(user_id, is_owner)
        messages.append({"role": "user", "content": user_text})

        bot_reply = await asyncio.to_thread(ask_ai, messages)

        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", bot_reply)

        if not is_owner:
            record_and_learn(norm_q, bot_reply)

        await message.reply_text(bot_reply, quote=True, reply_to_message_id=message.id)

    except Exception as e:
        await message.reply_text(
            f"⚠️ माफ़ करना, अभी सर्वर व्यस्त है।\n`Error: {str(e)}`",
            quote=True,
            reply_to_message_id=message.id
        )

    finally:
        stop_typing.set()
        typing_task.cancel()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    print(
        f"{BOT_NAME} बोट पोर्ट {PORT} पर चालू हो गया है "
        f"(Base URL: {G4F_BASE_URL}, API Key: {'Yes' if G4F_API_KEY else 'No'}, "
        f"Log Channel: {LOG_GROUP_ID}, Free Providers: {len(FREE_PROVIDERS)})..."
    )
    app.run()
