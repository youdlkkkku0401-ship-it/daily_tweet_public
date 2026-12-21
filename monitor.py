import json
import time
import os
from datetime import datetime
from googleapiclient.discovery import build
import random
import requests
import traceback
from googleapiclient.errors import HttpError
import sys

#エラー判定
has_error = False

# YouTube API設定
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY")
youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

# ファイルパス
CHANNELS_FILE = "channels.json"
SUBSCRIBER_DATA_FILE = "subscriber_data.json"

#待機時間設定
wait_time = 86400

def load_channels():
    """channelsファイルを読み込む"""
    with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def load_subscriber_data():
    """前回の登録者数データを読み込む"""
    if os.path.exists(SUBSCRIBER_DATA_FILE):
        with open(SUBSCRIBER_DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"last_updated": "", "channels": {}}

def save_subscriber_data(data):
    """登録者数データを保存"""
    with open(SUBSCRIBER_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def chunk_list(lst, size):
    for i in range(0, len(lst), size):
        yield lst[i:i + size]

#YourubeAPI取得
def get_youtube_subscribers_batch(channel_ids):
    global has_error
    all_results = {}
    
    for chunk in chunk_list(channel_ids, 50):
        try:
            response = youtube.channels().list(
                part="statistics",
                id=",".join(chunk)
            ).execute()
            
        #YoutubeAPIエラー取得
        except HttpError as e:
            send_discord_notification(f"YouTube APIエラー: {e.resp.status} - {e}")
            has_error = True
            sys.exit(1)
            
        for item in response["items"]:
            all_results[item["id"]] = int(
                item["statistics"]["subscriberCount"]
            )
    return all_results

#Discord通知
def send_discord_notification(message):
    global has_error
    webhook_url = os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook_url:
        print("Discord webhook not found")
        return
    data = {"content": message}
    try:
        response = requests.post(
            webhook_url,
            json=data,
            timeout=10
        )
    except Exception as e:
        print(f"Discord通知失敗: {e}")
        has_error = True

# buffer投稿
def post_to_buffer(post_content):
    token = os.getenv("BUFFER_ACCESS_TOKEN")
    profile_id = os.getenv("BUFFER_PROFILE_ID")
    global has_error

    print("BUFFER_ACCESS_TOKEN exists:", bool(token))
    print("BUFFER_ACCESS_TOKEN length:", len(token) if token else 0)
    print("BUFFER_PROFILE_ID exists:", bool(profile_id))

    query = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess {
          post {
            id
            text
            status
          }
        }
        ... on MutationError {
          message
        }
      }
    }
    """

    variables = {
        "input": {
            "text": post_content,
            "channelId": profile_id,
            "schedulingType": "automatic",
            "mode": "shareNow"
        }
    }

    def send_post():
        response = requests.post(
            "https://api.buffer.com",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json"
            },
            json={
                "query": query,
                "variables": variables
            },
            timeout=30
        )
    
        print("Buffer status:", response.status_code)
        print("Buffer response:", response.text)
    
        response.raise_for_status()
    
        data = response.json()
    
        if "errors" in data:
            raise Exception(str(data["errors"]))
    
        result = data["data"]["createPost"]
    
        if "message" in result:
            raise Exception(result["message"])
    
        return result

    try:
        # 初回投稿
        return send_post()

    except Exception as e:
        error_message = str(e)
        has_error = True

        # 重複投稿
        if "already got this one" in error_message:
            print("Buffer重複投稿")
            raise

        # Buffer側の投稿エラー
        if "Failed to publish post" in error_message:
            print("Buffer投稿エラー")
            time.sleep(10)
            try:
                return send_post()
            except Exception as retry_error:
                print("Buffer再試行失敗:", str(retry_error))
                raise

        # その他のエラー
        print("Bufferその他のエラー")
        raise

#-------------#
#--　メイン　--#
#-------------#
def check_subscriber_increases():
    global has_error
    #データロード
    channels = load_channels()
    subscriber_data = load_subscriber_data()
    channel_ids = list(channels.values())
    current_subscribers_map = get_youtube_subscribers_batch(channel_ids)

    p = 0
    for channel_name, channel_id in channels.items():
        #登録者数読み込み
        current_subscribers = current_subscribers_map.get(channel_id)
        current_subscribers_comma = f"{current_subscribers:,}"
        if current_subscribers is None:
            continue
        
        # 前回の数値を確認
        previous_subscribers = subscriber_data["channels"].get(
            channel_name, {}).get("subscribers", 0)
        
        # 初回取得時はスキップ (今後の追加のために残す)
        if previous_subscribers == 0:
            subscriber_data["channels"][channel_name] = {
                "subscribers": current_subscribers,
                "last_checked": datetime.now().isoformat(),
                "pending_post": True
            }
            save_subscriber_data(subscriber_data)
            continue
        
        # 登録者数の増加をチェック
        increase = current_subscribers - previous_subscribers
        #千位の数値
        Kdigit = (current_subscribers // 1000) % 10 #1000の位

        #ツイート条件設定
        post_content = None
        #データ取得
        channel_data = subscriber_data["channels"].get(channel_name, {})
        if increase > 0:
            pending_post = subscriber_data["channels"].get(channel_name, {}).get("pending_post")
            last_posted_day = subscriber_data["channels"].get(channel_name, {}).get("last_posted_day")
            last_post_fan = subscriber_data["channels"].get(channel_name, {}).get("last_post_fan",current_subscribers)

            # 前回投稿から5000増加判定
            if last_post_fan and last_posted_day:
                can_post = True
                over5K = (current_subscribers - last_post_fan) >= 5000 #前回postから5000以上増加
                last_posted_dt = datetime.fromisoformat(last_posted_day)
                elapsed = datetime.now() - last_posted_dt
                
                if pending_post:
                    if elapsed.total_seconds() >= wait_time and not over5K:
                        pending_post = channel_data["pending_post"] = False
                    else:
                        pending_post = channel_data["pending_post"] = True
                        can_post = False
            else:
                can_post = False
                    
            #10万人突破
            if previous_subscribers // 100000  < current_subscribers // 100000:
                current_million = current_subscribers // 100000 * 10
                post_content = f"#{channel_name} さんが登録者 {current_million}万人 を達成しました！🎉"
                
            #1万人達成
            elif previous_subscribers // 10000  < current_subscribers // 10000:
                current_man = current_subscribers // 10000
                post_content = f"#{channel_name} さんが登録者 {current_man}万人 に到達しました"

            #奇数の時
            elif current_subscribers % 2000 == 1000:
            #elif ((over5K and not pending_post) or current_subscribers % 2000 == 1000):
                if can_post:
                    #投稿差分計算(+***人
                    post_increase = current_subscribers - last_post_fan
                    if post_increase==0:
                            post_increase = 1000
        
                    #日付計算/*日)
                    if last_posted_day:
                        last_posted_dt = datetime.fromisoformat(last_posted_day)
                        delta = datetime.now() - last_posted_dt
                        days = delta.days
                        elapsed_text = f"(+{post_increase}人/{days}日)"
                    else:
                        last_count_day = datetime(2026, 5, 8)
                        delta = datetime.now() - last_count_day
                        days = delta.days
                        elapsed_text = f"(+{post_increase}人)"
                        
                        
                    #ツイッター投稿テキスト
                    post_content = (f" {channel_name} さん\n"
                                    f"登録者数が {current_subscribers_comma}人 に到達しました\n"
                                    f"{elapsed_text}")
                    post_content += "\u200b" * random.randint(1, 2)
                
            # データ更新
            channel_data["subscribers"] = current_subscribers
            channel_data["last_checked"] = datetime.now().isoformat()
            if current_subscribers%1000==0:
                if not post_content:
                    send_discord_notification(f"更新：{channel_name}：{current_subscribers}人(＋{increase}人）")
                    if not pending_post:
                        channel_data["last_posted_day"] = datetime.now().isoformat()
                        channel_data["last_post_fan"] = current_subscribers
    
            try:
                if post_content:
                    # API呼び出し制限対策4分割
                    if p >= 1:
                        time.sleep(random.randint(20, 50))
                    p += 1
                    print(f"投稿：{channel_name} : {current_subscribers}人（＋{increase}人）")
                    channel_data["last_posted_day"] = datetime.now().isoformat()
                    channel_data["last_post_fan"] = current_subscribers
                    
                    ##### Buffer,Discordに送信 #####
                    send_discord_notification(post_content)
                    post_to_buffer(post_content)
                    
            
            
            except Exception as e:
                print(f"Buffer投稿エラー：{e}")
                has_error = True
                send_discord_notification(f"Buffer投稿エラー\n{traceback.format_exc()}")
                subscriber_data["channels"][channel_name] = channel_data
                #subscriber_data["last_updated"] = datetime.now().isoformat()
                send_discord_notification(datetime.now().isoformat())
                save_subscriber_data(subscriber_data)
                
            subscriber_data["channels"][channel_name] = channel_data
            subscriber_data["last_updated"] = datetime.now().isoformat()

    save_subscriber_data(subscriber_data)
    print(f"[JSON保存完了] {channel_name}: {channel_data.get('last_post_fan')}")

if __name__ == "__main__":
    try:
        check_subscriber_increases()
    except Exception:
        error_message = traceback.format_exc()
        print(error_message)
        send_discord_notification(f"実行エラー\n`{error_message[:1500]}`")
        has_error = True
        raise
    # すべての処理が終わった後に判定
    if has_error:
        raise Exception("処理中にエラーが発生しました")
    
