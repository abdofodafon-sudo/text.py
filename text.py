import sys
import os
import subprocess
import signal

# ================= Auto Install Requirements =================
def install_requirements():
    packages = {
        'telebot': 'pyTelegramBotAPI',
        'requests': 'requests'
    }
    for module_name, package_name in packages.items():
        try:
            __import__(module_name)
        except ImportError:
            print(f"📦 Installing {package_name}...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", package_name])

install_requirements()
# =========================================================

import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
import requests
import json
import time
import random
import threading
import ast
import queue
from pathlib import Path
from requests.adapters import HTTPAdapter

# ================= Configuration =================
TOKEN = "7947694611:AAHKmL8afDTRPkYyfiKUJkLmddLZQ-Stvlw"

if not TOKEN or ":" not in TOKEN:
    print("❌ خطأ: التوكن غير صالح!")
    sys.exit(1)

bot = telebot.TeleBot(
    TOKEN,
    parse_mode=None,
    threaded=True,
    num_threads=5
)

class Config:
    MAX_WORKERS = 5         # ⬅️ تم تقليل العمال لتجنب حظر الـ API (Rate Limiting)
    TIMEOUT = 8
    REFRESH_RATE = 2        # وقت الانتظار عند الوصول لنهاية الصفحات
    MAX_RETRIES = 3
    POOL_SIZE = 80
    TASK_DELAY_MIN = 1.0    # ⬅️ تأخير لا يقل عن ثانية
    TASK_DELAY_MAX = 3.5    # ⬅️ تأخير عشوائي لمحاكاة المستخدم البشري
    MAX_QUEUE_SIZE = 2000

BASE_URL = "https://api.tikspark.xyz/graphql"
ACCOUNTS_DIR = Path('./Accounts')
ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)

FETCH_QUERY = """
query FetchOrders($page: Int!) {
    getOrders(page: $page) {
        _id type videoLink tiktokerUsername avatar score priority
    }
}
"""

ACTION_QUERY = """
mutation ActionOrder($orderId: ID!, $validationData: ValidationDataInput!) {
    actionOrder(orderId: $orderId, validationData: $validationData) {
        score
        taskProgress { count startTime taskProgressLimit }
    }
}
"""

SUCCESSFUL_VALIDATIONS = {
    "followers": {"attempts": 1, "initialNumber": 20026.0, "timeSpent": 7103.0, "actualCount": 20027, "source": "CLIENT_CRONET"},
    "likes": {"attempts": 1, "initialNumber": 10.0, "timeSpent": 8368.0, "actualCount": 13, "source": "CLIENT_CRONET"},
    "comments": {"attempts": 1, "initialNumber": 4.0, "timeSpent": 19788.0, "actualCount": 7, "source": "CLIENT_CRONET"}
}

# ================= Global States =================
user_states = {}
running_tasks = {}
state_lock = threading.Lock()

def safe_edit_message(chat_id, message_id, text, markup=None):
    try:
        bot.edit_message_text(text, chat_id, message_id, reply_markup=markup)
        return True
    except Exception as e:
        if "message is not modified" in str(e):
            return False
        return False

# ================= Helper Functions =================
def get_validation(task_type):
    if task_type in SUCCESSFUL_VALIDATIONS:
        base = SUCCESSFUL_VALIDATIONS[task_type].copy()
        base["timeSpent"] = float(base["timeSpent"] + random.randint(-50, 50))
        return base
    return {
        "attempts": 1,
        "initialNumber": float(random.randint(10, 50)),
        "timeSpent": float(random.randint(6000, 12000)),
        "actualCount": random.randint(15, 60),
        "source": "CLIENT_CRONET"
    }

def check_headers(headers):
    payload = {
        "operationName": "FetchOrders",
        "variables": {"page": 1},
        "query": FETCH_QUERY
    }
    try:
        resp = requests.post(BASE_URL, json=payload, headers=headers, timeout=6)
        if resp.status_code == 200:
            data = resp.json()
            if "errors" not in data:
                return True, "OK"
            return False, "GraphQL Error"
        return False, f"HTTP {resp.status_code}"
    except Exception as e:
        return False, str(e)

def load_accounts():
    accounts = {}
    try:
        for f in ACCOUNTS_DIR.glob("*.json"):
            try:
                with open(f, "r", encoding="utf-8") as file:
                    data = json.load(file)
                    if "name" in data and "headers" in data:
                        accounts[data["name"]] = data["headers"]
            except:
                pass
    except:
        pass
    return accounts

def save_account(name, headers):
    with open(ACCOUNTS_DIR / f"{name}.json", "w", encoding="utf-8") as f:
        json.dump({"name": name, "headers": headers}, f, indent=4, ensure_ascii=False)

def delete_account_file(name):
    try:
        (ACCOUNTS_DIR / f"{name}.json").unlink(missing_ok=True)
    except:
        pass

# ================= Core Bot Logic =================
def process_order(bot_session, order, dashboard_state):
    order_id = order.get('_id')
    task_type = order.get('type', '')
    validation = get_validation(task_type)
    
    payload_action = {
        "operationName": "ActionOrder",
        "variables": {"orderId": order_id, "validationData": validation},
        "query": ACTION_QUERY
    }
    
    # ⬅️ تأخير زمني لتفادي الحظر من السيرفر
    time.sleep(random.uniform(Config.TASK_DELAY_MIN, Config.TASK_DELAY_MAX))
    try:
        resp = bot_session.post(BASE_URL, json=payload_action, timeout=Config.TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            if "errors" not in data:
                score = data.get('data', {}).get('actionOrder', {}).get('score', 0)
                with state_lock:
                    dashboard_state["success_count"] += 1
                    dashboard_state["total_points"] += score
                return "SUCCESS"
            else:
                # ⬅️ طباعة الخطأ لمعرفة سبب رفض المنصة للمهمة
                error_msg = data['errors'][0].get('message', 'Unknown Error')
                print(f"⚠️ السيرفر رفض المهمة {order_id}: {error_msg}")
        else:
            print(f"⚠️ خطأ اتصال HTTP: {resp.status_code}")
    except Exception as e:
        print(f"⚠️ خطأ أثناء التنفيذ: {e}")
    return "FAILED"

def worker_loop(bot_session, task_queue, dashboard_state, chat_id, queued_orders):
    while running_tasks.get(chat_id, {}).get("is_active"):
        try:
            order = task_queue.get(timeout=1)
        except queue.Empty:
            continue

        try:
            process_order(bot_session, order, dashboard_state)
        finally:
            order_id = order.get('_id')
            with state_lock:
                queued_orders.discard(order_id)
            task_queue.task_done()

def run_farming_task(chat_id, acc_name, headers):
    clean_headers = {}
    for k, v in headers.items():
        if isinstance(v, (dict, list)):
            clean_headers[k] = json.dumps(v)
        else:
            clean_headers[k] = str(v)

    bot_session = requests.Session()
    adapter = HTTPAdapter(
        pool_connections=Config.POOL_SIZE,
        pool_maxsize=Config.POOL_SIZE,
        max_retries=Config.MAX_RETRIES
    )
    bot_session.mount("https://", adapter)
    bot_session.headers.update(clean_headers)
    
    ok, msg = check_headers(clean_headers)
    if not ok:
        try:
            bot.send_message(chat_id, f"❌ خطأ في حساب {acc_name}")
        except:
            pass
        return

    dashboard_state = {
        "account": acc_name,
        "status": "Running",
        "success_count": 0,
        "total_points": 0,
        "start_time": time.time(),
        "is_active": True
    }
    running_tasks[chat_id] = dashboard_state
    
    task_queue = queue.Queue(maxsize=Config.MAX_QUEUE_SIZE)
    queued_orders = set()

    for _ in range(Config.MAX_WORKERS):
        t = threading.Thread(
            target=worker_loop, 
            args=(bot_session, task_queue, dashboard_state, chat_id, queued_orders),
            daemon=True
        )
        t.start()

    try:
        bot.send_message(chat_id, f"✅ تم تشغيل: {acc_name}\n⚙️ العمال: {Config.MAX_WORKERS}\n⏱️ وضع التخفي مفعل (تأخير زمني)")
    except:
        pass
    
    fetch_fails = 0
    current_page = 1

    while running_tasks.get(chat_id, {}).get("is_active"):
        if fetch_fails >= 25:
            dashboard_state["status"] = "Stopped"
            try:
                bot.send_message(chat_id, f"⚠️ تم إيقاف {acc_name} بسبب فشل الجلب المتكرر")
            except:
                pass
            break
            
        payload_fetch = {
            "operationName": "FetchOrders",
            "variables": {"page": current_page},
            "query": FETCH_QUERY
        }
        
        try:
            resp = bot_session.post(BASE_URL, json=payload_fetch, timeout=Config.TIMEOUT)
            if resp.status_code == 200:
                data = resp.json()
                if "errors" not in data:
                    orders = data.get('data', {}).get('getOrders', [])
                    if orders:
                        fetch_fails = 0
                        added_new = False
                        for o in orders:
                            order_id = o.get('_id')
                            
                            with state_lock:
                                is_new = order_id not in queued_orders
                                if is_new:
                                    queued_orders.add(order_id)
                                    
                            if is_new:
                                try:
                                    task_queue.put(o, timeout=0.5)
                                    added_new = True
                                except queue.Full:
                                    with state_lock:
                                        queued_orders.discard(order_id)
                                    break 

                        current_page += 1
                        time.sleep(0.5) 
                    else:
                        current_page = 1
                        fetch_fails = 0
                        time.sleep(Config.REFRESH_RATE)
                else:
                    fetch_fails += 1
                    current_page = 1
                    time.sleep(Config.REFRESH_RATE)
        except Exception as e:
            fetch_fails += 1
            current_page = 1
            time.sleep(Config.REFRESH_RATE)

# ================= Telegram Handlers =================
def generate_main_menu():
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("🚀 تشغيل حساب", callback_data="run_acc"),
        InlineKeyboardButton("➕ إضافة حساب", callback_data="add_acc")
    )
    markup.add(
        InlineKeyboardButton("🗑️ حذف حساب", callback_data="del_acc"),
        InlineKeyboardButton("📊 حالة النظام", callback_data="status")
    )
    markup.add(InlineKeyboardButton("🛑 إيقاف التشغيل", callback_data="stop_task"))
    return markup

@bot.message_handler(commands=['start'])
def send_welcome(message):
    try:
        bot.reply_to(
            message,
            "🎯 **مرحباً بك** ⚡\n\nاختر من القائمة:",
            parse_mode="Markdown",
            reply_markup=generate_main_menu()
        )
    except:
        bot.reply_to(
            message,
            "مرحباً بك! اختر من القائمة:",
            reply_markup=generate_main_menu()
        )

@bot.message_handler(commands=['help'])
def send_help(message):
    bot.reply_to(message, "📚 استخدم /start")

@bot.message_handler(content_types=['document'])
def handle_document(message):
    try:
        document = message.document
        if not document.file_name.endswith('.json'):
            bot.reply_to(message, "❌ أرسل ملف JSON فقط!")
            return

        bot.reply_to(message, "⏳ جاري الحفظ...")

        file_info = bot.get_file(document.file_id)
        downloaded_file = bot.download_file(file_info.file_path)
        file_path = ACCOUNTS_DIR / document.file_name
        
        with open(file_path, 'wb') as new_file:
            new_file.write(downloaded_file)
            
        bot.reply_to(message, "✅ تم الحفظ!", reply_markup=generate_main_menu())
    except Exception as e:
        bot.reply_to(message, f"❌ خطأ: {e}")

@bot.callback_query_handler(func=lambda call: True)
def handle_query(call):
    chat_id = call.message.chat.id
    accounts = load_accounts()
    message_id = call.message.message_id

    try:
        if call.data == "add_acc":
            bot.answer_callback_query(call.id)
            msg = bot.send_message(chat_id, "📝 أرسل اسم الحساب:")
            bot.register_next_step_handler(msg, process_add_name)

        elif call.data == "run_acc":
            bot.answer_callback_query(call.id)
            if not accounts:
                bot.send_message(chat_id, "❌ لا توجد حسابات!")
                return
            markup = InlineKeyboardMarkup()
            for name in accounts:
                markup.add(InlineKeyboardButton(f"▶️ {name}", callback_data=f"start_{name}"))
            markup.add(InlineKeyboardButton("🔙 رجوع", callback_data="back_main"))
            safe_edit_message(chat_id, message_id, "📋 اختر الحساب:", markup)

        elif call.data.startswith("start_"):
            acc_name = call.data.split("_", 1)[1]
            bot.answer_callback_query(call.id, f"✅ تشغيل {acc_name}...")
            if chat_id in running_tasks and running_tasks[chat_id].get("is_active"):
                bot.send_message(chat_id, "⚠️ حساب يعمل بالفعل!")
                return
            headers = accounts.get(acc_name)
            if headers:
                threading.Thread(target=run_farming_task, args=(chat_id, acc_name, headers), daemon=True).start()
            else:
                bot.send_message(chat_id, "❌ الحساب غير موجود!")

        elif call.data == "del_acc":
            bot.answer_callback_query(call.id)
            if not accounts:
                bot.send_message(chat_id, "❌ لا توجد حسابات!")
                return
            markup = InlineKeyboardMarkup()
            for name in accounts:
                markup.add(InlineKeyboardButton(f"❌ {name}", callback_data=f"remove_{name}"))
            markup.add(InlineKeyboardButton("🔙 رجوع", callback_data="back_main"))
            safe_edit_message(chat_id, message_id, "🗑️ اختر للحذف:", markup)

        elif call.data.startswith("remove_"):
            acc_name = call.data.split("_", 1)[1]
            delete_account_file(acc_name)
            bot.answer_callback_query(call.id, "✅ تم الحذف")
            safe_edit_message(chat_id, message_id, f"✅ تم حذف: {acc_name}", generate_main_menu())

        elif call.data == "status":
            bot.answer_callback_query(call.id)
            state = running_tasks.get(chat_id)
            if not state or not state.get("is_active"):
                bot.send_message(chat_id, "ℹ️ لا توجد مهام حالياً.")
                return
            
            elapsed = int(time.time() - state["start_time"])
            hours, rem = divmod(elapsed, 3600)
            minutes, seconds = divmod(rem, 60)
            
            text = (
                f"📊 الحالة\n"
                f"👤 {state['account']}\n"
                f"💰 {state['total_points']} نقطة\n"
                f"✅ {state['success_count']} مهمة\n"
                f"⏱️ {hours:02d}:{minutes:02d}:{seconds:02d}"
            )
            
            markup = InlineKeyboardMarkup()
            markup.add(InlineKeyboardButton("🔄 تحديث", callback_data="status"))
            markup.add(InlineKeyboardButton("🔙 رجوع", callback_data="back_main"))
            
            safe_edit_message(chat_id, message_id, text, markup)

        elif call.data == "stop_task":
            if chat_id in running_tasks and running_tasks[chat_id].get("is_active"):
                running_tasks[chat_id]["is_active"] = False
                bot.answer_callback_query(call.id, "🛑 جاري الإيقاف...")
                safe_edit_message(chat_id, message_id, "🛑 تم إرسال أمر الإيقاف.", generate_main_menu())
            else:
                bot.answer_callback_query(call.id, "ℹ️ لا يوجد شيء.")

        elif call.data == "back_main":
            bot.answer_callback_query(call.id)
            safe_edit_message(chat_id, message_id, "🏠 القائمة الرئيسية", generate_main_menu())

    except Exception as e:
        print(f"Error: {e}")
        try:
            bot.answer_callback_query(call.id)
        except:
            pass

def process_add_name(message):
    try:
        name = message.text.strip()
        if not name:
            bot.reply_to(message, "❌ الاسم فارغ!")
            return
        user_states[message.chat.id] = {"temp_name": name}
        msg = bot.send_message(message.chat.id, "📋 أرسل الهيدرز:")
        bot.register_next_step_handler(msg, process_add_headers)
    except:
        pass

def process_add_headers(message):
    chat_id = message.chat.id
    raw_text = message.text
    name = user_states.get(chat_id, {}).get("temp_name", f"Account_{random.randint(100,999)}")
    
    try:
        start = raw_text.find('{')
        end = raw_text.rfind('}')
        
        if start != -1 and end != -1:
            dict_string = raw_text[start:end+1]
            headers_dict = ast.literal_eval(dict_string)
            
            if isinstance(headers_dict, dict):
                save_account(name, headers_dict)
                bot.send_message(chat_id, f"✅ تم حفظ {name}!", reply_markup=generate_main_menu())
            else:
                raise ValueError("ليس Dictionary")
        else:
            raise ValueError("لا توجد أقواس {}")
    except:
        bot.send_message(chat_id, "❌ خطأ في الصيغة!", reply_markup=generate_main_menu())

# ================= Start Bot =================
def main():
    print("=" * 50)
    print("🤖 BOT STARTING...")
    print("=" * 50)
    
    try:
        bot.remove_webhook()
        time.sleep(1)
        
        bot_info = bot.get_me()
        print(f"✅ البوت: @{bot_info.username}")
        print("📡 يعمل بوضعية Producer-Consumer + Pagination...")
        print("🛡️ نظام الحماية من الحظر مفعل...")
        print("=" * 50)
        
        bot.polling(
            none_stop=True,
            interval=1,
            timeout=30,
            long_polling_timeout=10
        )
        
    except KeyboardInterrupt:
        print("\n👋 توقف يدوي")
        sys.exit(0)
    except Exception as e:
        print(f"❌ خطأ: {e}")
        time.sleep(5)
        main()

if __name__ == "__main__":
    main()
