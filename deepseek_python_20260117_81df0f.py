from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import List, Dict, Optional
import json
import asyncio
from datetime import datetime
import httpx
import os
from dotenv import load_dotenv
import logging
import aiofiles

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

load_dotenv()

app = FastAPI(
    title="DeepSeek Collaborative Chat",
    description="Real-time collaborative chat with DeepSeek AI integration",
    version="1.0.0"
)

# Настройки CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Модели данных
class Message(BaseModel):
    user: str
    text: str
    timestamp: Optional[str] = None

class ChatConfig(BaseModel):
    max_history_size: int = 1000
    auto_save_interval: int = 300

class ChatRoom:
    def __init__(self, config: ChatConfig = ChatConfig()):
        self.config = config
        self.messages: List[Dict] = []
        self.active_connections: List[WebSocket] = []
        self.users = set()
        self.chat_file = "data/chat_history.json"
        self.backup_dir = "data/backups"
        self.setup_directories()
        self.load_chat_history()
    
    def setup_directories(self):
        """Создать необходимые директории"""
        os.makedirs("data", exist_ok=True)
        os.makedirs(self.backup_dir, exist_ok=True)
    
    async def load_chat_history(self):
        """Асинхронная загрузка истории чата из файла"""
        try:
            if os.path.exists(self.chat_file):
                async with aiofiles.open(self.chat_file, 'r', encoding='utf-8') as f:
                    content = await f.read()
                    self.messages = json.loads(content)
                logger.info(f"Загружено {len(self.messages)} сообщений из файла")
                
                # Собираем уникальных пользователей
                self.users = {msg.get("user", "") for msg in self.messages if msg.get("user")}
                self.users.discard("DeepSeek AI")
                self.users.discard("System")
                
            else:
                self.messages = []
                # Создаем приветственное сообщение
                welcome_msg = {
                    "id": 1,
                    "user": "DeepSeek AI",
                    "text": "Добро пожаловать в совместный чат с DeepSeek AI! История сообщений сохраняется между перезапусками.",
                    "timestamp": datetime.now().isoformat(),
                    "type": "ai"
                }
                self.messages.append(welcome_msg)
                await self.save_chat_history()
                logger.info("Создан новый чат с приветственным сообщением")
                
        except json.JSONDecodeError as e:
            logger.error(f"Ошибка при чтении JSON файла: {e}")
            # Создаем резервную копию поврежденного файла
            backup_path = f"{self.backup_dir}/corrupted_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            if os.path.exists(self.chat_file):
                import shutil
                shutil.copy2(self.chat_file, backup_path)
                logger.info(f"Создана резервная копия поврежденного файла: {backup_path}")
            self.messages = []
        except Exception as e:
            logger.error(f"Ошибка при загрузке истории чата: {e}")
            self.messages = []
    
    async def save_chat_history(self):
        """Асинхронное сохранение истории чата в файл"""
        try:
            # Ограничиваем размер истории
            if len(self.messages) > self.config.max_history_size:
                messages_to_save = self.messages[-self.config.max_history_size:]
                logger.info(f"История чата ограничена до {self.config.max_history_size} сообщений (было {len(self.messages)})")
            else:
                messages_to_save = self.messages
            
            async with aiofiles.open(self.chat_file, 'w', encoding='utf-8') as f:
                await f.write(json.dumps(messages_to_save, ensure_ascii=False, indent=2))
            
            logger.info(f"Сохранено {len(messages_to_save)} сообщений в файл")
        except Exception as e:
            logger.error(f"Ошибка при сохранении истории чата: {e}")
    
    async def add_message(self, message: dict):
        """Добавить сообщение и сохранить в файл"""
        self.messages.append(message)
        
        # Обновляем список пользователей
        if message.get("user") and message.get("type") == "user":
            self.users.add(message.get("user"))
        
        await self.save_chat_history()
    
    async def connect(self, websocket: WebSocket, username: str = ""):
        await websocket.accept()
        self.active_connections.append(websocket)
        if username:
            self.users.add(username)
        logger.info(f"Новое подключение: {username}. Всего подключений: {len(self.active_connections)}")
    
    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(f"Пользователь отключился. Осталось подключений: {len(self.active_connections)}")
    
    async def broadcast(self, message: dict):
        """Отправить сообщение всем подключенным клиентам"""
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception as e:
                logger.error(f"Ошибка при отправке сообщения: {e}")
                disconnected.append(connection)
        
        # Удаляем отключенные соединения
        for connection in disconnected:
            self.disconnect(connection)
    
    def get_recent_messages(self, limit: int = 50):
        """Получить последние сообщения"""
        return self.messages[-limit:]
    
    async def search_messages(self, keyword: str, limit: int = 20):
        """Асинхронный поиск сообщений по ключевому слову"""
        results = []
        keyword_lower = keyword.lower()
        
        for msg in reversed(self.messages):
            if (keyword_lower in msg.get('text', '').lower() or 
                keyword_lower in msg.get('user', '').lower()):
                results.append(msg)
                if len(results) >= limit:
                    break
        
        return results
    
    async def create_backup(self):
        """Создать резервную копию чата"""
        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_file = f"{self.backup_dir}/chat_backup_{timestamp}.json"
            
            async with aiofiles.open(backup_file, 'w', encoding='utf-8') as f:
                await f.write(json.dumps(self.messages, ensure_ascii=False, indent=2))
            
            logger.info(f"Создана резервная копия: {backup_file}")
            return backup_file
        except Exception as e:
            logger.error(f"Ошибка при создании бэкапа: {e}")
            raise
    
    def get_stats(self):
        """Получить статистику чата"""
        total = len(self.messages)
        ai_messages = sum(1 for msg in self.messages if msg.get("type") == "ai")
        user_messages = total - ai_messages
        
        # Самые активные пользователи
        user_counts = {}
        for msg in self.messages:
            if msg.get("type") == "user":
                user = msg.get("user", "Аноним")
                user_counts[user] = user_counts.get(user, 0) + 1
        
        most_active = sorted(user_counts.items(), key=lambda x: x[1], reverse=True)[:5]
        
        return {
            "total_messages": total,
            "ai_messages": ai_messages,
            "user_messages": user_messages,
            "active_users": len(self.users),
            "most_active_users": most_active,
            "first_message": self.messages[0]["timestamp"] if self.messages else None,
            "last_message": self.messages[-1]["timestamp"] if self.messages else None
        }

# Инициализация чата
chat_room = ChatRoom()

# Конфигурация DeepSeek API
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_API_URL = "https://api.deepseek.com/v1/chat/completions"

async def get_deepseek_response(user_message: str, context: List[Dict] = None) -> str:
    """Получение ответа от DeepSeek API"""
    if not DEEPSEEK_API_KEY:
        return "⚠️ API ключ не настроен. Пожалуйста, настройте DEEPSEEK_API_KEY в переменных окружения."
    
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json"
    }
    
    messages = []
    if context:
        # Берем последние 5 сообщений как контекст
        for msg in context[-5:]:
            role = "assistant" if msg.get("type") == "ai" else "user"
            messages.append({"role": role, "content": msg.get("text", "")})
    
    messages.append({"role": "user", "content": user_message})
    
    payload = {
        "model": "deepseek-chat",
        "messages": messages,
        "stream": False,
        "max_tokens": 1000,
        "temperature": 0.7
    }
    
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(DEEPSEEK_API_URL, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]["content"]
    except httpx.HTTPStatusError as e:
        error_msg = f"Ошибка API: {e.response.status_code}"
        logger.error(f"{error_msg} - {e.response.text}")
        return f"❌ {error_msg}. Проверьте API ключ и баланс."
    except Exception as e:
        logger.error(f"Ошибка при обращении к DeepSeek API: {e}")
        return "❌ Ошибка соединения с DeepSeek. Попробуйте позже."

# WebSocket endpoint
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    
    try:
        # Получаем имя пользователя при подключении
        data = await websocket.receive_json()
        username = data.get("username", "Аноним").strip()
        
        await chat_room.connect(websocket, username)
        
        # Отправляем историю чата
        if chat_room.messages:
            await websocket.send_json({
                "type": "history",
                "data": chat_room.get_recent_messages(100)
            })
        
        # Отправляем статистику
        stats = chat_room.get_stats()
        await websocket.send_json({
            "type": "stats",
            "data": stats
        })
        
        while True:
            data = await websocket.receive_json()
            
            if data["type"] == "message":
                text = data["text"].strip()
                
                if not text:
                    continue
                
                timestamp = datetime.now().isoformat()
                
                # Создаем сообщение пользователя
                message_data = {
                    "id": len(chat_room.messages) + 1,
                    "user": username,
                    "text": text,
                    "timestamp": timestamp,
                    "type": "user"
                }
                
                # Добавляем в историю
                await chat_room.add_message(message_data)
                
                # Рассылаем всем
                await chat_room.broadcast({
                    "type": "new_message",
                    "data": message_data
                })
                
                # Если это вопрос к AI
                is_question = (text.strip().endswith('?') or 
                             len(text.split()) > 3)  # Более 3 слов считаем вопросом
                
                if is_question and DEEPSEEK_API_KEY:
                    # Отправляем уведомление о "печати"
                    await chat_room.broadcast({
                        "type": "ai_typing",
                        "user": "DeepSeek AI"
                    })
                    
                    # Получаем ответ от DeepSeek
                    context_messages = chat_room.get_recent_messages(5)
                    ai_response = await get_deepseek_response(text, context_messages)
                    
                    # Создаем сообщение от AI
                    ai_message_data = {
                        "id": len(chat_room.messages) + 1,
                        "user": "DeepSeek AI",
                        "text": ai_response,
                        "timestamp": datetime.now().isoformat(),
                        "type": "ai"
                    }
                    
                    # Добавляем в историю
                    await chat_room.add_message(ai_message_data)
                    
                    # Рассылаем всем
                    await chat_room.broadcast({
                        "type": "new_message",
                        "data": ai_message_data
                    })
            
            elif data["type"] == "search":
                keyword = data.get("keyword", "").strip()
                if keyword:
                    results = await chat_room.search_messages(keyword, 20)
                    await websocket.send_json({
                        "type": "search_results",
                        "data": results,
                        "keyword": keyword
                    })
            
            elif data["type"] == "get_stats":
                stats = chat_room.get_stats()
                await websocket.send_json({
                    "type": "stats",
                    "data": stats
                })
    
    except WebSocketDisconnect:
        chat_room.disconnect(websocket)
    except Exception as e:
        logger.error(f"Ошибка в WebSocket соединении: {e}")
        chat_room.disconnect(websocket)

# API endpoints
@app.get("/")
async def root():
    return {
        "message": "DeepSeek Collaborative Chat API",
        "version": "1.0.0",
        "endpoints": {
            "web_chat": "/chat",
            "api_docs": "/docs",
            "ws_chat": "/ws (WebSocket)",
            "messages": "/api/messages",
            "stats": "/api/stats",
            "search": "/api/search"
        },
        "stats": chat_room.get_stats()
    }

@app.get("/chat")
async def get_chat_page():
    """Веб-интерфейс чата"""
    return FileResponse("chat.html")

@app.get("/api/messages")
async def get_messages(limit: int = 50, offset: int = 0):
    """Получить сообщения с пагинацией"""
    total = len(chat_room.messages)
    start = max(0, total - offset - limit)
    end = total - offset
    messages = chat_room.messages[max(0, start):end]
    
    return {
        "messages": messages,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": start > 0
    }

@app.get("/api/stats")
async def get_stats():
    """Статистика чата"""
    return chat_room.get_stats()

@app.get("/api/search")
async def search_messages(q: str = "", limit: int = 20):
    """Поиск по сообщениям"""
    if not q:
        return {"results": [], "count": 0}
    
    results = await chat_room.search_messages(q, limit)
    return {
        "results": results,
        "count": len(results),
        "query": q
    }

@app.post("/api/backup")
async def create_backup():
    """Создать резервную копию чата"""
    try:
        backup_file = await chat_room.create_backup()
        return {
            "status": "success",
            "backup_file": os.path.basename(backup_file),
            "message": "Резервная копия создана успешно",
            "timestamp": datetime.now().isoformat()
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/backups")
async def list_backups():
    """Список резервных копий"""
    backups = []
    if os.path.exists(chat_room.backup_dir):
        for file in os.listdir(chat_room.backup_dir):
            if file.endswith('.json'):
                file_path = os.path.join(chat_room.backup_dir, file)
                stats = os.stat(file_path)
                backups.append({
                    "filename": file,
                    "size": stats.st_size,
                    "created": datetime.fromtimestamp(stats.st_ctime).isoformat(),
                    "modified": datetime.fromtimestamp(stats.st_mtime).isoformat()
                })
    
    backups.sort(key=lambda x: x["created"], reverse=True)
    return {"backups": backups}

@app.post("/api/clear")
async def clear_chat_history(confirm: bool = False, backup: bool = True):
    """Очистить историю чата"""
    if not confirm:
        raise HTTPException(
            status_code=400, 
            detail="Требуется подтверждение. Установите confirm=true"
        )
    
    if backup:
        await chat_room.create_backup()
    
    old_count = len(chat_room.messages)
    chat_room.messages = []
    chat_room.users = set()
    
    # Добавляем системное сообщение
    system_msg = {
        "id": 1,
        "user": "System",
        "text": f"История чата была очищена. Предыдущая история содержала {old_count} сообщений.",
        "timestamp": datetime.now().isoformat(),
        "type": "system"
    }
    chat_room.messages.append(system_msg)
    await chat_room.save_chat_history()
    
    # Оповещаем всех
    await chat_room.broadcast({
        "type": "system_message",
        "data": {
            "text": "История чата была очищена администратором.",
            "timestamp": datetime.now().isoformat()
        }
    })
    
    return {
        "status": "success",
        "message": "История чата очищена",
        "old_message_count": old_count,
        "new_message_count": len(chat_room.messages)
    }

@app.post("/api/send")
async def send_message(message: Message):
    """Отправить сообщение через REST API"""
    if not message.text.strip():
        raise HTTPException(status_code=400, detail="Сообщение не может быть пустым")
    
    timestamp = message.timestamp or datetime.now().isoformat()
    message_data = {
        "id": len(chat_room.messages) + 1,
        "user": message.user or "API User",
        "text": message.text,
        "timestamp": timestamp,
        "type": "user"
    }
    
    await chat_room.add_message(message_data)
    
    # Рассылаем через WebSocket
    await chat_room.broadcast({
        "type": "new_message",
        "data": message_data
    })
    
    return {"status": "success", "message": message_data}

# Авто-сохранение
async def auto_save():
    """Автоматическое сохранение каждые 5 минут"""
    while True:
        await asyncio.sleep(chat_room.config.auto_save_interval)
        try:
            await chat_room.save_chat_history()
            logger.info("Авто-сохранение истории чата выполнено")
        except Exception as e:
            logger.error(f"Ошибка при авто-сохранении: {e}")

@app.on_event("startup")
async def startup_event():
    """Запуск при старте приложения"""
    asyncio.create_task(auto_save())
    logger.info(f"Чат запущен. Загружено {len(chat_room.messages)} сообщений")
    logger.info(f"API ключ DeepSeek: {'Настроен' if DEEPSEEK_API_KEY else 'Не настроен'}")
    logger.info(f"Документация API доступна по адресу: /docs")

@app.on_event("shutdown")
async def shutdown_event():
    """Действия при завершении работы"""
    logger.info("Сохранение истории чата перед завершением...")
    await chat_room.save_chat_history()
    logger.info("Приложение завершено")

if __name__ == "__main__":
    import uvicorn
    
    # Определяем порт из переменных окружения
    port = int(os.getenv("PORT", 8000))
    
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=port,
        log_level="info"
    )