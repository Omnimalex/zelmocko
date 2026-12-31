import os
import re
from pyrogram import Client, filters, enums
from pyrogram.types import Message
from pymongo import MongoClient
from g4f.client import Client as G4FClient

# ================= कॉन्फ़िगरेशन (अपनी डिटेल्स यहाँ डालें) =================
API_ID = 12345678                  # अपना API_ID डालें
API_HASH = "आपका_API_HASH"          # अपना API_HASH डालें
BOT_TOKEN = "आपका_BOT_TOKEN"        # @BotFather से मिला टोकन
MONGO_URL = "mongodb+srv://..."    # आपका MongoDB Atlas URL
OWNER_ID = 123456789               # अपनी टेलीग्राम Numeric User ID डालें
BOT_NAME = "Miss"                  # बोट का नाम
MIN_COUNT_TO_LEARN = 2             # कितनी बार पूछे जाने पर बोट जवाब याद कर ले
# =====================================================================

app = Client("g4f_mongo_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
ai_client = G4FClient()

# MongoDB कनेक्शन
mongo_client = MongoClient(MONGO_URL)
db = mongo_client["G4F_ChatBot_DB"]
chats_col = db["user_chats"]       # यूज़र की पर्सनल चैट हिस्ट्री के लिए
faq_col = db["learned_answers"]    # बार-बार पूछे जाने वाले सवालों की मेमोरी के लिए


# टेक्स्ट को साफ करने का फंक्शन (ताकि "Hi", "hi!", "HI?" एक ही माना जाए)
def normalize_text(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r'[^\w\s]', '', text)
    return " ".join(text.split())


# MongoDB से यूज़र की पुरानी चैट निकालना (Short Reply + Name + Owner सेटिंग के साथ)
def get_user_history(user_id: int, is_owner: bool):
    user_data = chats_col.find_one({"user_id": user_id})
    
    # हर जवाब छोटा और सीधा रखने के लिए कॉमन नियम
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
        # आखिरी 10 मैसेज ही भेजेंगे ताकि रिस्पॉन्स तेज़ रहे और एरर न आए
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
    # Owner के लिए हमेशा AI से ही फ्रेश जवाब लाना बेहतर रहता है
    if is_owner:
        return None
    doc = faq_col.find_one({"question": norm_question})
    if doc and doc.get("count", 0) >= MIN_COUNT_TO_LEARN and doc.get("answer"):
        return doc["answer"]
    return None


# सवाल की गिनती बढ़ाना और जवाब सेव करना
def record_and_learn(norm_question: str, answer: str):
    # सिर्फ 2 से 150 अक्षर तक के आम सवाल ही याद करे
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
            f"मेरा नाम **{BOT_NAME}** है। मुझसे कुछ भी पूछें, मैं छोटे और सटीक जवाब दूँगा।\n"
            "पुरानी चैट डिलीट करने के लिए `/clear` लिखें।"
        )


# /clear कमांड (यूज़र की अपनी चैट हिस्ट्री रीसेट करने के लिए)
@app.on_message(filters.command("clear") & filters.private)
async def clear_cmd(client: Client, message: Message):
    user_id = message.from_user.id
    chats_col.delete_one({"user_id": user_id})
    await message.reply_text("🗑️ आपकी पुरानी चैट हिस्ट्री MongoDB से डिलीट कर दी गई है!")


# /clearcache कमांड (सिर्फ Owner के लिए - सीखे हुए FAQ जवाब साफ़ करने के लिए)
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
        f"• सीखे हुए पक्के जवाब: `{learned_count}`"
    )


# सभी प्राइवेट टेक्स्ट मैसेज का जवाब देना
@app.on_message(filters.text & filters.private & ~filters.command(["start", "clear", "clearcache", "stats"]))
async def chat_handler(client: Client, message: Message):
    user_id = message.from_user.id
    user_text = message.text
    is_owner = (user_id == OWNER_ID)
    norm_q = normalize_text(user_text)

    # 1. पहले चेक करें कि क्या बोट को यह सवाल पहले से याद है?
    cached_reply = get_learned_answer(norm_q, is_owner)
    if cached_reply:
        faq_col.update_one({"question": norm_q}, {"$inc": {"count": 1}})
        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", cached_reply)
        return await message.reply_text(cached_reply)

    # 2. अगर याद नहीं है, तो टाइपिंग एक्शन दिखाएँ और g4f से पूछें
    await client.send_chat_action(message.chat.id, enums.ChatAction.TYPING)
    wait_msg = await message.reply_text("सोच रहा हूँ... 🤔")

    try:
        messages = get_user_history(user_id, is_owner)
        messages.append({"role": "user", "content": user_text})

        response = ai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages
        )
        bot_reply = response.choices[0].message.content

        # यूज़र हिस्ट्री सेव करें
        save_message(user_id, "user", user_text)
        save_message(user_id, "assistant", bot_reply)

        # अगर नॉर्मल यूज़र का सवाल है तो सीखने (count बढ़ाने) के लिए सेव करें
        if not is_owner:
            record_and_learn(norm_q, bot_reply)

        await wait_msg.edit_text(bot_reply)

    except Exception as e:
        await wait_msg.edit_text(f"⚠️ माफ़ करना, अभी सर्वर व्यस्त है। कृपया दोबारा कोशिश करें।\n\n`Error: {str(e)}`")


print(f"{BOT_NAME} बोट चालू हो गया है...")
app.run()
