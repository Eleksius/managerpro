import sqlite3
import asyncio
import re
import socks  # <-- Добавили импорт для работы с прокси
from google import genai
from telethon import TelegramClient, events, types
from telethon.tl.functions.channels import GetFullChannelRequest
import config

# Настройка нового клиента Gemini
ai_client = genai.Client(api_key=config.GEMINI_KEY)


def init_db():
    conn = sqlite3.connect('sales_bot.db')
    cursor = conn.cursor()
    cursor.execute('''CREATE TABLE IF NOT EXISTS leads 
        (admin TEXT PRIMARY KEY, count INTEGER, channels TEXT, last_text TEXT, status TEXT)''')
    conn.commit()
    return conn


db_conn = init_db()


async def ask_gemini(system_prompt, user_data=""):
    try:
        response = await ai_client.aio.models.generate_content(
            model='gemini-1.5-flash',
            contents=system_prompt + user_data,
        )
        if response and response.text:
            return response.text.strip()
        return ""
    except Exception as e:
        print(f"[-] Ошибка Gemini: {e}")
        return ""


def extract_admin(text):
    if not text: return None
    match = re.search(r'(?:админ|реклама|связь|contact|manager|owner|пишите):\s*(@\w+)', text, re.IGNORECASE)
    return match.group(1) if match else None


# --- НАСТРОЙКА КЛИЕНТА TELEGRAM С ПРОКСИ ---
# Если у тебя HTTP прокси вместо SOCKS5, замени socks.SOCKS5 на socks.HTTP
proxy_settings = (socks.HTTP, 'localhost', 10809)  # <-- Измени порт, если нужно

client = TelegramClient(
    'session_pro',
    config.API_ID,
    config.API_HASH,
    proxy=proxy_settings  # <-- Передаем настройки прокси сюда
)


@client.on(events.NewMessage(chats=config.MONITOR_CHANNELS))
async def handler(event):
    if not event.entities: return

    # 1. Проверка через Gemini
    is_ad = await ask_gemini(config.PROMPT_FILTER, event.text)
    if not is_ad or "ДА" not in is_ad.upper():
        return

    # 2. Поиск ссылки на канал
    target_channel = None
    for ent in event.entities:
        if isinstance(ent, types.MessageEntityMention):
            target_channel = event.text[ent.offset:ent.offset + ent.length]
            break
        elif isinstance(ent, types.MessageEntityTextUrl):
            if 't.me/' in ent.url:
                target_channel = ent.url.split('/')[-1]
                break
        elif isinstance(ent, types.MessageEntityUrl):
            url_text = event.text[ent.offset:ent.offset + ent.length]
            if 't.me/' in url_text:
                target_channel = url_text.split('/')[-1]
                break

    if target_channel:
        try:
            full = await client(GetFullChannelRequest(target_channel))
            admin = extract_admin(full.full_user.about)

            if admin:
                cursor = db_conn.cursor()
                cursor.execute("SELECT count, channels FROM leads WHERE admin = ?", (admin,))
                res = cursor.fetchone()

                if res:
                    new_count = res[0] + 1
                    current_ch = res[1]
                    new_ch = f"{current_ch}, {event.chat.username}" if event.chat.username not in current_ch else current_ch
                    cursor.execute("UPDATE leads SET count=?, channels=?, last_text=?, status='new' WHERE admin=?",
                                   (new_count, new_ch, event.text, admin))
                else:
                    cursor.execute("INSERT INTO leads VALUES (?, ?, ?, ?, ?)",
                                   (admin, 1, str(event.chat.username or "unknown"), event.text, 'new'))
                db_conn.commit()
                print(
                    f"[+] Найдена реклама: {target_channel}. Админ: {admin}. В базе закупов: {res[0] + 1 if res else 1}")
        except Exception as e:
            print(f"[-] Не удалось спарсить {target_channel}: {e}")


async def sender_loop():
    while True:
        cursor = db_conn.cursor()
        cursor.execute("SELECT admin, count, channels, last_text FROM leads WHERE count >= 2 AND status = 'new'")
        leads = cursor.fetchall()

        for admin, count, channels, promo in leads:
            prompt = config.PROMPT_SALES.format(admin=admin, count=count, channels=channels, promo_text=promo[:200])
            message = await ask_gemini(prompt)

            if message:
                try:
                    await client.send_message(admin, message)
                    cursor.execute("UPDATE leads SET status = 'sent' WHERE admin = ?", (admin,))
                    db_conn.commit()
                    print(f"[SUCCESS] Предложение отправлено админу {admin}")
                    await asyncio.sleep(600)
                except Exception as e:
                    print(f"[-] Ошибка отправки {admin}: {e}")
                    cursor.execute("UPDATE leads SET status = 'error' WHERE admin = ?", (admin,))
                    db_conn.commit()

        await asyncio.sleep(1800)


async def main():
    await client.start()
    print("[!] Скрипт запущен через локальный прокси. Слушаю каналы...")
    await asyncio.gather(client.run_until_disconnected(), sender_loop())


if __name__ == '__main__':
    asyncio.run(main())