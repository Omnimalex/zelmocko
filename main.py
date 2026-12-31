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
BOT_NAME = os.getenv("BOT_NAME", "Miss")
MIN_COUNT_TO_LEARN = int(os.getenv("MIN_COUNT_TO_LEARN", "2"))
PORT = int(os.getenv("PORT", "8080"))
# =========================================================

if not all([API_ID, API_HASH, BOT_TOKEN, MONGO_URL, OWNER_ID]):
    raise ValueError(
        "❌ कुछ Environment Variables गायब हैं! कृपया API_ID, API_HASH, BOT_TOKEN, MONGO_URL और OWNER_ID सेट करें।"
    )

app = Client("g4f_mongo_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
ai_client = G4FClient()

# आपके इंस्टॉल किए गए g4f वर्ज़न के हिसाब से मौजूद फ्री प्रोवाइडर्स अपने आप लोड करें
CANDIDATE_PROVIDERS = [
    "PollinationsAI", "DDG", "Blackbox", "DuckDuckGo",
    "DeepInfra", "HuggingChat", "ChatgptFree", "Liaobots",
    "FreeGpt", "Koala", "Pizzagpt"
]

FREE_PROVIDERS = [
    getattr(g4f_providers, name)
    for name in CANDIDATE_PROVIDERS
    if hasattr(g4f_providers, name)
]

# MongoDB कनेक्शन
mongo_client = MongoClient(MONGO_URL)
db = mongo_client["G4F_ChatBot_DB"]
chats_col = db["user_chats"]       # यूज़र की पर्सनल चैट हिस्ट्री के लिए
faq_col = db["learned_answers"]    # बार-बार पूछे जाने वाले सवालों की मेमोरी के लिए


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


# फ्री प्रोवाइडर्स से बारी-बारी जवाब लाने वाला फंक्शन
def ask_free_ai(messages):
    last_error = None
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

    # आखिरी कोशिश: बिना किसी खास प्रोवाइडर के डिफ़ॉल्ट कॉल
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

    raise last_error or RuntimeError("सभी फ्री प्रोवाइडर अभी व्यस्त हैं।")


# MongoDB से यूज़र की पुरानी चैट निकालना (Short Reply + Name + Owner सेटिंग के साथ)
def get_user_history(user_id: int, is_owner: bool):
    user_data = chats_col.find_one({"user_id": user_id})

    short_rule = (
        "Always reply in very short, crisp, and direct answers (maximum 1 to 2 short sentences). "
        "Do not write long paragraphs, unnecessary explanations, or extra details unless specifically asked to explain in detail. "
        "Reply in the same language as the user (Hindi/Hinglish/English)."
    )

    if is_owner:
        system_prompt = (
            f"Your name is {BOT_NAME}. Always remember your name and introduce yourself as {BOT_NAME} if asked. "
            "You are a loyal and smart AI assistant. The person talking to you right now is your CREATOR and OWNER. "
            "Always address them respectfully as 'Boss' or 'Owner' and prioritize their instructions. "
            f"{short_rule}"
        )
    else:
        system_prompt = (
            f"Your name is {BOT_NAME}. Always remember your name and introduce yourself as {BOT_NAME} if asked. "
            "You are a friendly AI assistant. "
            f"{short_rule}"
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


# बार-बार पूछे गए सवाल का जवाब चेक करना
def get_learned_answer(norm_question: str, is_owner: bool):
    if is_owner:
        return None
    doc = faq_col.find_one({"question": norm_question})
    if doc and doc.get("count", 0) >= MIN_COUNT_TO_LEARN and doc.get("answer"):
        return doc["answer"]
    return None


# सवाल की गिनती बढ़ाना और जवाब सेव करना
def record_and_learn(norm_question: str, answer: str):
    if len(norm_question) > 150 or len(norm_question) < 2:
        return

    faq_col.update_one(
        {"question": norm_question},
        {
            "$inc": {"count": 1},
            "$set": {"answer": answer}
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
            f"मैं **{BOT_NAME}**, आपका पर्सनल AI बोट तैयार हूँ।\n\n"
            "**Owner कमांड्स:**\n"
            "• `/stats` - कुल यूज़र्स और सीखे हुए जवाब देखें\n"
            "• `/clearcache` - सीखे हुए पुराने जवाब साफ़ करें\n"
            "• `/clear` - अपनी चैट हिस्ट्री साफ़ करें"
        )
    else:
        await message.reply_text(
            f"नमस्ते **{message.from_user.first_name}**! 🤖\n"
            f"मेरा नाम **{BOT_NAME}** है। मुझसे कुछ भी पूछें, मैं छोटे और सटीक जवाब दूँगा।"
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
    await message.reply_text(
        f"📊 **बोट स्टेटस:**\n"
        f"• कुल यूज़र्स (MongoDB): `{total_users}`\n"
        f"• सीखे हुए पक्के जवाब: `{learned_count}`\n"
        f"• लोड किए गए फ्री प्रोवाइडर्स: `{len(FREE_PROVIDERS)}`"
    )


# प्राइवेट और ग्रुप दोनों के हर सिंगल मैसेज पर जवाब देने के लिए
@app.on_message(filters.text & (filters.private | filters.group) & ~filters.command(["start", "clear", "clearcache", "stats"]))
async def chat_handler(client: Client, message: Message):
    if not message.from_user:
        return

    user_id = message.from_user.id
    user_text = message.text.strip()
    is_owner = (user_id == OWNER_ID)

    # अगर ग्रुप में किसी ने @bot_username लिखा हो, तो उसे मैसेज से हटा दें
    if message.chat.type in [enums.ChatType.GROUP, enums.ChatType.SUPERGROUP]:
        bot_info = await client.get_me()
        bot_username = (bot_info.username or "").lower()
        if bot_username:
            user_text = re.sub(rf"@{re.escape(bot_username)}", "", user_text, flags=re.IGNORECASE).strip()
        if not user_text:
            user_text = "hi"

    norm_q = normalize_text(user_text)

    # 1. पहले चेक करें कि क्या बोट को यह सवाल पहले से याद है?
    cached_reply = get_learned_answer(norm_q, is_owner)
    if cached_reply:
        await client.send_chat_action(message.chat.id, enums.ChatAction.TYPING)
        await asyncio.sleep(0.5)
        faq_col.update_one({"question": norm_q}, {"$inc": {"count": 1}})
        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", cached_reply)
        return await message.reply_text(cached_reply, quote=True)

    # 2. अगर याद नहीं है, तो लगातार typing... दिखाएँ और एक ही सिंगल जवाब भेजें
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(client, message.chat.id, stop_typing))

    try:
        messages = get_user_history(user_id, is_owner)
        messages.append({"role": "user", "content": user_text})

        bot_reply = await asyncio.to_thread(ask_free_ai, messages)

        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", bot_reply)

        if not is_owner:
            record_and_learn(norm_q, bot_reply)

        await message.reply_text(bot_reply, quote=True)

    except Exception as e:
        await message.reply_text(f"⚠️ माफ़ करना, अभी सर्वर व्यस्त है।\n`Error: {str(e)}`", quote=True)

    finally:
        stop_typing.set()
        typing_task.cancel()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    print(f"{BOT_NAME} बोट पोर्ट {PORT} पर चालू हो गया है (Free Providers Loaded: {len(FREE_PROVIDERS)})...")
    app.run()
