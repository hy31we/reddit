import os
from dotenv import load_dotenv
import discord
from discord.ext import tasks, commands
from discord import app_commands
import praw
import sqlite3
import asyncio

# ----------------------------
# ENV 로드
# ----------------------------
load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
REDDIT_CLIENT_ID = os.getenv("REDDIT_CLIENT_ID")
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET")
REDDIT_USER_AGENT = os.getenv("REDDIT_USER_AGENT")

# ❗ 포럼 채널 ID 입력 (일반 채널 ID 넣으면 안 됨)
CHANNEL_ID = 1445804479919296634 

# ----------------------------
# Reddit 인증
# ----------------------------
reddit = praw.Reddit(
    client_id=REDDIT_CLIENT_ID,
    client_secret=REDDIT_CLIENT_SECRET,
    user_agent=REDDIT_USER_AGENT
)

# ----------------------------
# DB 준비
# ----------------------------
conn = sqlite3.connect("subreddits.db")
cur = conn.cursor()

# 테이블: 구독 목록 (스레드 ID 포함)
cur.execute("""
CREATE TABLE IF NOT EXISTS subscribed_subreddits (
    name TEXT PRIMARY KEY,
    thread_id INTEGER
)
""")

# 테이블: 마지막 포스트 기록 (중복 방지 핵심)
cur.execute("""
CREATE TABLE IF NOT EXISTS last_posts (
    subreddit TEXT PRIMARY KEY,
    last_id TEXT,
    last_timestamp REAL
)
""")

# 기존 DB 사용자 호환을 위한 컬럼 추가
try:
    cur.execute("ALTER TABLE subscribed_subreddits ADD COLUMN thread_id INTEGER")
except sqlite3.OperationalError:
    pass
try:
    cur.execute("ALTER TABLE last_posts ADD COLUMN last_timestamp REAL")
except sqlite3.OperationalError:
    pass 

conn.commit()

# ----------------------------
# Discord Bot 설정
# ----------------------------
intents = discord.Intents.default()
intents.guilds = True  # 포럼 채널 제어를 위해 필수
bot = commands.Bot(command_prefix="!", intents=intents)

# ----------------------------
# Slash Commands
# ----------------------------
class SubredditCommands(app_commands.Group):
    
    # 🔹 [수정됨] 관리자 권한(Administrator)이 있는 사람만 이 명령어를 볼 수/쓸 수 있음
    @app_commands.command(name="subscribe", description="지정한 서브레딧을 구독 목록에 추가합니다.")
    @app_commands.default_permissions(administrator=True) 
    async def subscribe(self, interaction: discord.Interaction, subreddit: str):
        # 채널 검증
        forum_channel = interaction.guild.get_channel(CHANNEL_ID)
        if not isinstance(forum_channel, discord.ForumChannel):
            return await interaction.response.send_message(
                f"❌ 설정된 CHANNEL_ID가 포럼 채널이 아닙니다.\n현재 ID: {CHANNEL_ID}", ephemeral=True
            )

        # 중복 구독 방지
        cur.execute("SELECT name FROM subscribed_subreddits WHERE name=?", (subreddit,))
        if cur.fetchone():
            return await interaction.response.send_message(f"⚠️ r/{subreddit} 은(는) 이미 구독 중입니다.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        try:
            # 1. 스레드 생성
            thread_with_message = await forum_channel.create_thread(
                name=f"r/{subreddit}",
                content=f"Retrieving posts from r/{subreddit}..."
            )
            created_thread = thread_with_message.thread
            
            # 2. DB 등록
            cur.execute("INSERT INTO subscribed_subreddits(name, thread_id) VALUES(?, ?)", (subreddit, created_thread.id))
            conn.commit()

            # 3. 사용자 응답
            await interaction.followup.send(f"✅ **r/{subreddit}** 스레드 생성 완료! (과거 글부터 전송 시작)")

        except Exception as e:
            await interaction.followup.send(f"❌ 스레드 생성 실패: {e}")

    # 🔹 [수정됨] 관리자 권한(Administrator) 설정 추가
    @app_commands.command(name="unsubscribe", description="구독 중인 서브레딧을 제거합니다.")
    @app_commands.default_permissions(administrator=True)
    async def unsubscribe(self, interaction: discord.Interaction, subreddit: str):
        cur.execute("DELETE FROM subscribed_subreddits WHERE name=?", (subreddit,))
        cur.execute("DELETE FROM last_posts WHERE subreddit=?", (subreddit,))
        conn.commit()

        await interaction.response.send_message(f"🗑️ r/{subreddit} 구독 해제됨! (생성된 스레드는 직접 삭제해야 합니다)", ephemeral=True)

    # 🔹 [수정됨] 리스트 조회도 관리자만 가능하게 설정 (원하면 이 데코레이터만 삭제하세요)
    @app_commands.command(name="list", description="현재 구독 중인 서브레딧 목록을 표시합니다.")
    @app_commands.default_permissions(administrator=True)
    async def list_subs(self, interaction: discord.Interaction):
        cur.execute("SELECT name, thread_id FROM subscribed_subreddits")
        subs = cur.fetchall()

        if not subs:
            return await interaction.response.send_message("📭 구독중인 서브레딧 없음", ephemeral=True)

        msg = "\n".join([f"- r/{s[0]} (Thread: <#{s[1]}>)" for s in subs])
        await interaction.response.send_message(f"📌 현재 구독 목록:\n{msg}", ephemeral=True)


bot.tree.add_command(SubredditCommands(name="sub"))

# ----------------------------
# Helper Functions
# ----------------------------
def get_media_urls(post):
    """게시물에서 이미지/동영상 URL만 추출"""
    media_urls = []
    
    # 1. 갤러리 (여러 장)
    if hasattr(post, "is_gallery") and post.is_gallery:
        if post.gallery_data and "items" in post.gallery_data:
            for item in post.gallery_data["items"]:
                media_id = item["media_id"]
                if hasattr(post, "media_metadata") and media_id in post.media_metadata:
                    info = post.media_metadata[media_id]
                    if info["status"] == "valid":
                        if "s" in info and "u" in info["s"]:
                            media_urls.append(info["s"]["u"].replace("&amp;", "&"))
                        elif "s" in info and "gif" in info["s"]:
                            media_urls.append(info["s"]["gif"].replace("&amp;", "&"))
    
    # 2. 일반 이미지/비디오
    else:
        if hasattr(post, "post_hint") and post.post_hint in ["image", "hosted:video", "rich:video"]:
            media_urls.append(post.url)
        elif post.url.lower().endswith(('.jpg', '.jpeg', '.png', '.webp', '.gif', '.mp4', '.webm')):
            media_urls.append(post.url)
            
    return media_urls

# ----------------------------
# Reddit Polling Logic (중복 방지 포함)
# ----------------------------
@tasks.loop(seconds=60)
async def reddit_polling():
    # 구독 목록 가져오기
    cur.execute("SELECT name, thread_id FROM subscribed_subreddits")
    subs = cur.fetchall()

    for sub_name, thread_id in subs:
        # 1. 스레드 채널 객체 확보
        target_thread = bot.get_channel(thread_id)
        if target_thread is None:
            try:
                target_thread = await bot.fetch_channel(thread_id)
            except:
                print(f"❌ 스레드 접근 불가: r/{sub_name} (ID: {thread_id})")
                continue

        try:
            # 2. 마지막 전송 기록 조회
            cur.execute("SELECT last_id, last_timestamp FROM last_posts WHERE subreddit=?", (sub_name,))
            row = cur.fetchone()
            last_post_id = row[0] if row else None
            last_post_time = row[1] if row and row[1] else 0.0

            subreddit = reddit.subreddit(sub_name)
            
            # 3. 게시글 가져오기 (최초: 전체 / 이후: 최신 50개)
            if last_post_id is None:
                print(f"📥 r/{sub_name}: 전체 과거 데이터 수집 시작 (최대 1000개)...")
                fetches = list(subreddit.new(limit=None))
            else:
                fetches = list(subreddit.new(limit=50))

        except Exception as e:
            print(f"⚠️ r/{sub_name} 조회 실패: {e}")
            continue

        if not fetches:
            continue

        # 4. 오래된 순서로 정렬 (Old -> New)
        posts_in_order = list(reversed(fetches))
        
        for post in posts_in_order:
            # ==========================================
            # [중복 방지 핵심 로직]
            # ==========================================
            # 저장된 시간보다 과거의 글이면 스킵
            if last_post_time and post.created_utc < last_post_time:
                continue
            
            # 시간이 같더라도 ID가 같으면(이미 보낸 글이면) 스킵
            if last_post_time and post.created_utc == last_post_time:
                if post.id == last_post_id:
                    continue

            # 텍스트(Self) 포스트 처리
            if post.is_self:
                # 텍스트 글은 안 보내지만, '봤다'는 표시는 남겨야 루프가 멈추지 않음
                cur.execute("INSERT OR REPLACE INTO last_posts(subreddit, last_id, last_timestamp) VALUES(?, ?, ?)", 
                            (sub_name, post.id, post.created_utc))
                conn.commit()
                continue

            # URL 추출
            media_urls = get_media_urls(post)

            # 미디어 없으면 스킵 (DB는 갱신)
            if not media_urls:
                cur.execute("INSERT OR REPLACE INTO last_posts(subreddit, last_id, last_timestamp) VALUES(?, ?, ?)", 
                            (sub_name, post.id, post.created_utc))
                conn.commit()
                continue

            # -------------------------
            # 전송 (URL만 전송)
            # -------------------------
            for url in media_urls:
                try:
                    await target_thread.send(url)
                    await asyncio.sleep(1.0) # 디스코드 미리보기 로딩 대기 및 스팸 방지
                except Exception as e:
                    print(f"❌ 전송 실패 (r/{sub_name}): {e}")

            # -------------------------
            # [중요] 전송 즉시 DB 갱신
            # -------------------------
            # 여기서 저장해야 봇이 꺼져도 중복 전송을 안 함
            cur.execute("INSERT OR REPLACE INTO last_posts(subreddit, last_id, last_timestamp) VALUES(?, ?, ?)", 
                        (sub_name, post.id, post.created_utc))
            conn.commit()
            
            # Rate Limit 방지 딜레이
            await asyncio.sleep(2.0)


@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"🌐 Logged in as {bot.user}")
    print(f"🎯 Target Forum Channel ID: {CHANNEL_ID}")
    reddit_polling.start()

bot.run(DISCORD_TOKEN)