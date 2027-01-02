"""Brick House SMM agent: writes posts with Claude and publishes them through Buffer."""
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

VIDEO = (".mp4", ".mov")
IMAGE = (".jpg", ".jpeg", ".png")


def send(url, body, headers):
    headers = {"Content-Type": "application/json", "User-Agent": "brickhouse-agent", **headers}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            return json.load(res)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"{url} answered {err.code}: {err.read().decode()[:500]}")


def buffer(query):
    data = send("https://api.buffer.com", {"query": query},
                {"Authorization": "Bearer " + os.environ["BUFFER_API_KEY"]})
    if data.get("errors"):
        raise RuntimeError("Buffer: " + data["errors"][0]["message"])
    return data["data"]


def get_channels():
    channels = {}
    for org in buffer("query { account { organizations { id } } }")["account"]["organizations"]:
        query = "query { channels(input: { organizationId: %s }) { id service } }" % json.dumps(org["id"])
        for ch in buffer(query)["channels"]:
            channels.setdefault(ch["service"], ch["id"])
    return channels


def write_posts(config, today):
    facts = [
        "Site: 30kbrickhouse.com, a 3D voxel house where people claim bricks for $10 each.",
        "A buyer can add a name, text, picture or link. It stays as long as the website is alive.",
        "Goal: $30,000 (3000 bricks), to pay for my wedding and build a 64 m2 house on land I own.",
        "Payment is by crypto.",
        f"Bricks sold so far: {config['bricks_sold']}.",
    ]
    if config.get("day_1_date"):
        day = (today - datetime.date.fromisoformat(config["day_1_date"])).days + 1
        facts.append(f"Today is Day {day} of the challenge. Start every post and caption with 'Day {day}'.")
    if config.get("news"):
        facts.append("News: " + config["news"])

    prompt = (
        "You write two short parts of my daily social media post, in first person, in simple "
        "English, for people in the EU and US. Be warm and honest.\n\nFACTS:\n- "
        + "\n- ".join(facts)
        + "\n\nUse only these facts. Never invent sales, buyers, numbers, quotes or urgency. "
        "Never promise profit or anything in return beyond the brick. "
        f"Today is {today:%A, %d %B %Y}, so pick a fresh angle.\n\n"
        + (f"My wishes for style and topic (the rules above still apply): {config['instructions']}\n\n"
           if config.get("instructions") else "")
        + "The day number, progress line and website are added automatically, so do NOT write them, "
        "and ignore any wish about format or hashtags.\n"
        'Answer with JSON only: {"main": "the main text, one or two sentences, at most 100 characters", '
        '"closing": "Get your brick, or something close to it, at most 30 characters, no punctuation at the end"}'
    )
    data = send(
        "https://api.anthropic.com/v1/messages",
        {"model": "claude-haiku-5-5", "max_tokens": 4000,
         "output_config": {"effort": "low"},
         "messages": [{"role": "user", "content": prompt}]},
        {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
    )
    text = "".join(b["text"] for b in data["content"] if b["type"] == "text")
    parts = json.loads(text[text.find("{"): text.rfind("}") + 1])

    day = ""
    if config.get("day_1_date"):
        day = f"#Day{(today - datetime.date.fromisoformat(config['day_1_date'])).days + 1} of "
    header = day + "selling ad space on online bricks to build an actual house"
    header = header[0].upper() + header[1:]

    def compose(main, closing):
        blocks = [header, f"Progress: {config['bricks_sold']}/3000", main,
                  f"{closing or 'Get your brick'}: 30kbrickhouse.com"]
        return "\n\n".join(b for b in blocks if b)

    main, closing = parts.get("main", "").strip(), parts.get("closing", "").strip().rstrip(" .:!")
    post = compose(main, closing)
    x = post if len(post) <= 280 else compose(main if len(main) <= 100 else "", "")
    return {"x": x, "instagram": post, "tiktok": post}


def pick(kinds, number):
    """Takes the files in the media folder in turn."""
    if not os.path.isdir("media"):
        return None
    files = sorted(f for f in os.listdir("media") if f.lower().endswith(kinds))
    return files[number % len(files)] if files else None


def media_url(name):
    repo, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    return f"https://cdn.jsdelivr.net/gh/{repo}@{sha}/media/{urllib.parse.quote(name)}"


def publish(service, channel_id, text, name):
    extra = ""
    if name:
        is_video = name.lower().endswith(VIDEO)
        extra += ", assets: [{ %s: { url: %s } }]" % ("video" if is_video else "image", json.dumps(media_url(name)))
        if service == "instagram":
            extra += ", metadata: { instagram: { type: %s, shouldShareToFeed: true } }" % ("reel" if is_video else "post")
    query = (
        "mutation { createPost(input: { text: %s, channelId: %s, schedulingType: automatic, mode: shareNow%s }) "
        "{ ... on PostActionSuccess { post { id } } ... on MutationError { message } } }"
    ) % (json.dumps(text, ensure_ascii=False), json.dumps(channel_id), extra)
    result = buffer(query)["createPost"]
    if "message" in result:
        raise RuntimeError(result["message"])


def main():
    with open("config.json", encoding="utf-8") as f:
        config = json.load(f)
    now = datetime.datetime.now(datetime.timezone.utc)
    today = now.date()
    test = os.environ.get("TEST_ONLY") == "true"

    posts = write_posts(config, today)
    number = today.toordinal()  # one post a day: the next file each day
    media = {
        "twitter": pick(IMAGE, number),
        "instagram": pick(IMAGE + VIDEO, number),
        "tiktok": pick(VIDEO, number),
    }
    text = {"twitter": posts["x"], "instagram": posts["instagram"], "tiktok": posts["tiktok"]}
    channels = get_channels()
    failed = False

    for service in text:
        print(f"\n===== {service} =====\n{text[service]}\nfile: {media[service]}")
        if service not in channels:
            print("SKIPPED: not connected in Buffer")
        elif service != "twitter" and not media[service]:
            print("SKIPPED: add a file to the media folder")
        elif test:
            print("TEST: not published")
        else:
            try:
                publish(service, channels[service], text[service], media[service])
                print("SENT to Buffer")
            except Exception as err:
                print("FAILED:", err)
                failed = True

    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
