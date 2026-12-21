# Edit Guard Bot

Telegram groups ke liye automated protection aur moderation bot.

- **Edit protection** — edited message hata deta hai (turant ya delay ke baad) aur user ko batata hai
- **Media timer** — photo, video, sticker, GIF, file, voice tay samay baad gayab
- **Media filters** — porn (asli + cartoon/hentai), gore aur drugs wali photo / sticker / video / GIF apne aap hatata hai; video ke kai frames scan hote hain; NudeNet confirm kare tab strike, 3 strike = ban; porn sticker packs poore block
- **Auto-moderation** — promotion/scam, DM baiting, incest, cuckold, sexual requests aur gande English words pakad kar delete / warn / mute / ban; har filter ka alag on/off
- **Flood control** — sticker spam, message burst aur copy-paste repeat par 30 minute mute
- **Content locks** — members ke links, forwards, files, videos, audio aur channel posts band
- **Blocklist** — chune hue words/phrases wale messages, captions, file names aur forward sources hatao
- **Moderation** — ban, kick, mute, warn (limit par automatic penalty), delete-with-action variants
- **Cleanup** — purge, per-user purge, join/leave notices aur bot ke apne notices auto-hide
- **Reports** — member `/report` kare to bot khud message check karta hai (scam, promotion, DM bait, porn photo/sticker) aur turant action leta hai; kuch clear na mile to admins ko action buttons milte hain
- **Saaf chat** — bot ke apne messages 1 minute baad khud hat jaate hain
- **Control panel** — `/settings` se sab kuch inline buttons se
- **"/" menu** — admins ko poori command list, members ko chhoti list

## Commands

Jahan user chunna ho: uske message par reply karo, ya user ID / `@username` likho.

### Protection

| Command | Kaam |
| --- | --- |
| `/settings` | Control panel |
| `/editdelay 2m` | Edited message itni der baad hatega (`off` = turant) |
| `/mediadelay 10m` | Media itni der baad hatega (`off` = band) |
| `/nsfw on` / `off` | Porn / nudity filter |
| `/gore on` / `off` | Khoon-kharaba, laash, accident wali media |
| `/drugs on` / `off` | Drugs wali media (cocaine, injection, ganja, pills...) |
| `/scan` | Kisi media par reply karo — har filter ka score dikhata hai (kuch delete nahi hota) |
| `/allowedit`, `/revokeedit` | Member ko edit ki chhoot do / wapas lo (locks aur blocklist se bhi chhoot) |
| `/allowmedia`, `/revokemedia` | Member ka media kabhi na hate (timer aur filter dono se chhoot) |
| `/allowlist` | Chhoot wale members ki list |

### Auto-moderation

Bade public groups ki aam problems ke liye — Hindi, Hinglish aur English dono samajhta hai
(`s3x`, `c.u.c.k`, `𝓭𝓶` jaise tricks bhi).

| Category | Default | Kya pakadta hai |
| --- | --- | --- |
| Promotion & scams | delete | account recovery/removal service, virtual number, "LMK :- @seller", trusted mm, invite links (t.me/+, WhatsApp, Discord), dusre group/channel ka @mention, "join my group", "sab log group join karo", bio link, earning/job scam, redeem code, paid service, naam mein link |
| DM baiting | delete | "girls dm me", "koi ladki ho to dm karo", "dm for fun", personal chat pitch |
| Incest | delete | incest/taboo/step-family words, apni family ke saath sexual baat |
| Cuckold | delete | cuck/cuckson/cuckold, bull, hotwife, wife sharing/swap |
| Sexual requests | delete | nudes maangna, porn bhejo, sexting, "M15 horny" |
| Dirty English words | delete | pussy, rape, slut, whore, dick, boobs, porn... |
| Hindi maa-behen gaali | off | madarchod, "teri maa ki ..." (chaho to `/gaali on`) |
| Phone numbers | delete | "063943 66268 call me", "+91 98765-43210", 9️⃣8️⃣7️⃣... (Indian, Pakistani, Bangladeshi aur +country code wale) |

Normal gaali (bc, chutiya, lode, wtf) par bot kuch nahi karta.

**Text par ban nahi:** text wale filters default mein sirf message delete karte hain. Ban sirf porn media par —
jab NudeNet nudity confirm kare, aur 24 ghante mein 3 baar ho. Chaho to kisi filter ko sakht kar sakte ho: `/promo ban`.

**Har filter alag hai** — ek band karne se baaki chalte rehte hain:

| Command | Filter |
| --- | --- |
| `/promo on` / `off` | Promotion & scams |
| `/dmbait on` / `off` | DM baiting |
| `/incest on` / `off` | Incest |
| `/cuckold on` / `off` | Cuckold |
| `/sexual on` / `off` | Sexual requests |
| `/badwords on` / `off` | Dirty English words |
| `/gaali on` / `off` | Hindi maa-behen gaali |
| `/phone on` / `off` | Phone numbers (default: warn) |
| `/antiflood on` / `off` | Flood control |

Har command ke jawab ke neeche buttons aate hain — **🗑 Delete · 🔇 Mute · 🚫 Ban · ⚠️ Warn · ⚪️ Off** — tap karke chuno ki us rule todne wale ko kya saza mile (abhi wala ● se dikhta hai).
Ya seedha likho: `/sexual ban`, `/badwords warn`, `/promo mute`.
Ya `/automod` panel mein button daba ke: off → delete → warn → mute (24h) → ban.

- Command ke saath kuch na likho (jaise `/promo`) to current setting dikhti hai.
- Pakka match = poora action; adhoora (borderline) match = sirf warning.
- Edit karke baad mein scam daalne wale bhi pakde jaate hain.
- Admins aur `/allowedit` wale members par filter nahi lagte.
- Har notice ke neeche **Lift ban / Unmute / Withdraw warning** button hai — galti ho to ek tap mein wapas.

| Command | Kaam |
| --- | --- |
| `/automod` | Saare filters ek panel mein |
| `/check <text>` | Dekho koi message kis filter mein aata (kuch delete nahi hota) |
| `/filterlog` | Pichhle automatic actions (7 din) |
| `/logchannel` | Har automatic action ek channel mein — reason aur message ke saath (neeche dekho) |
| `/stats` / `/stats 7d` | Bot ne kya kiya aur kyu — kitne ban/mute/delete, kis wajah se, kisne decide kiya |
| `/blockpack` | Sticker par reply karo — poora pack block |
| `/unblockpack` | Pack wapas allow |
| `/packs` | Blocked packs ki list |

**Log channel:** bot har automatic ban, mute, warning aur delete ek channel mein post karta hai, taaki
galtiyan pakdi ja sakein. Har post mein: kis user par, kya action, kyu (rule ya AI ka reason), **kisne
decide kiya** (word filter / AI local / AI confirmed by Claude / media scan / flood control), poora message
aur jis message ka reply tha. Media ke liye scores aur sticker pack ka link. Drugs/gore wali photo-video
spoiler ke peeche dobara post hoti hai taaki check kar sako. **Porn/nude media kabhi copy nahi hoti**
(usme minors ho sakte hain — wo illegal hai): uski jagah ek **pixelated preview** (16 bade blocks,
video ke 4 frames tak) aata hai — body ki koi detail nahi, par dikh jaata hai ki photo dukaan, cartoon
ya insaan ki thi, yaani galat delete pakad sakte ho. Stickers ke liye pack ka link hi kaafi hai. Ban/mute wali post par
**Lift ban / Unmute** button hai. Har raat 23:55 (IST) din ki report aati hai.

1. Ek **private** channel banao, bot ko admin banao (*Post messages* ke saath).
2. Group mein: `/logchannel @channelname` — ya channel ki koi post group mein forward karke us par `/logchannel` reply karo.
3. Sirf channel ka admin hi link kar sakta hai. Band: `/logchannel off`.

**Explicit media strikes:** sirf tab strike jab NudeNet nudity confirm kare (baaki explicit/gore/drugs media bas delete); 24 ghante mein 3 strike = ban

**Media spam:** koi 10 minute mein 4 explicit ya gore media bheje (kisi bhi model ne pakda ho) to turant ban — ek-do galat delete se kisi aam member par ye nahi lagta. Drugs wala filter isme nahi ginta. Ek user ke liye "media removed" notice minute mein ek hi baar aata hai, taaki spam ke time chat notices se na bhare. `MEDIA_SPAM_LIMIT` env se number badlo (`0` = band).
(`/settings` → Explicit filter se 2 / 3 / 5 / off). Jis sticker pack se explicit sticker aaye, wo pack
us group mein apne aap block ho jaata hai; jin packs ke naam mein hi nsfw/porn/hentai/18+ jaisa ho, wo bhi.
Shirtless ladke jaisi photos ab nahi hatti — male photo mein "breast" detection ke liye bahut zyada confidence chahiye.

### Content control

Group ko copyright / policy strikes se bachane ke liye.

| Command | Kaam |
| --- | --- |
| `/lock files videos` | Content type band karo. Types: `links`, `forwards`, `files`, `videos`, `audio`, `channels`, `all` |
| `/unlock files` | Wapas chalu |
| `/locks` | Kya-kya locked hai |
| `/block word, phrase` | Blocklist mein jodo (comma se alag) |
| `/unblock word` | Blocklist se hatao |
| `/blocklist` | Poori blocklist |
| `/del` | Reply kiya hua message delete |
| `/purge` | Reply kiye message se neeche tak sab delete; ya `/purge 50` = aakhri 50 (max 500) |
| `/purgeuser` | Member ke pichhle 48 ghante ke messages delete |

Blocklist yahan match karti hai: message text, caption, file ka naam, aur jis channel se forward hua uska naam. Admins aur `/allowedit` wale members par locks/blocklist lagu nahi hote.

### Moderation

| Command | Kaam |
| --- | --- |
| `/ban [time] [reason]` | Ban (jaise `/ban 1d spam`) |
| `/dban` | Ban + reply kiya hua message delete |
| `/unban` | Ban hatao |
| `/kick`, `/dkick` | Chat se nikalo (wapas aa sakta hai) |
| `/mute [time] [reason]`, `/dmute` | Chup karao |
| `/unmute` | Mute hatao |
| `/warn [reason]`, `/dwarn` | Warning do; limit par mute / remove / ban apne aap |
| `/unwarn`, `/clearwarns` | Ek warning wapas lo / record saaf karo |
| `/warns` | Warning record |
| `/whois` | Member ki profile |

### Chat tools

| Command | Kaam |
| --- | --- |
| `/pin [loud]`, `/unpin` | Pin / unpin |
| `/setwelcome <text>` | Naye members ke liye greeting (`{name}`, `{group}`) |
| `/welcome on` / `off` | Greeting chalu / band |
| `/setrules <text>` | Chat rules publish karo |

### Sabke liye

`/rules`, `/report`, `/warns`, `/id`, `/help`

Time format: `30s`, `10m`, `1h 30m`, `1d`.

## Setup

1. [@BotFather](https://t.me/BotFather) se bot banao aur token lo.
2. BotFather mein `/setprivacy` → **Disable** karo taaki bot sab messages dekh sake.
3. Bot ko group mein **admin** banao: **Delete messages**, **Ban users** aur **Pin messages** ke saath.
4. Server par Docker se chalao:

```bash
docker build -t edit-guard-bot .
```

```bash
docker run -d --name editguard --restart unless-stopped -e BOT_TOKEN=123456:ABC... -v editguard:/data edit-guard-bot
```

Naya code aane par update:

```bash
./update.sh
```

## Media detection kaise kaam karta hai

Sab kuch server par hi chalta hai — koi API key nahi, koi photo bahar nahi jaati (AI moderation sirf text dekhta hai).

| Model | Kya pakadta hai |
| --- | --- |
| [NudeNet](https://github.com/notAI-tech/NudeNet) 640m | Asli photos mein nudity (body-part detection) |
| [Marqo NSFW classifier](https://huggingface.co/Marqo/nsfw-image-detection-384) | Porn — asli photo aur cartoon/hentai/anime dono |
| [CLIP](https://github.com/openai/CLIP) ViT-B/32 | Gore aur drugs — image ko likhe hue descriptions se compare karta hai |

- Photo aur static sticker poore scan hote hain. Video, GIF aur video sticker se 4 frames + thumbnail nikaal ke scan hote hain (20 MB tak; usse badi file ka sirf thumbnail).
- NudeNet akela donut aur seb (apple) ko bhi "breast" samajh leta hai, isliye NudeNet ka hit tabhi maana jaata hai jab classifier bhi agree kare.
- CLIP tabhi action leta hai jab photo kisi gore/drug description se sabse zyada mile **aur** sach mein us jaisi dikhe; ketchup, train, video game, cake, dukaan/dry fruit wala, thele wala jaisi cheezein "safe" list mein hain.
- 422 aam photos (COCO dataset — log, khana, beach, sports, gaadiyan) par test kiya: ek bhi galat delete nahi.
- Galat delete ho raha ho ya kuch chhoot raha ho to us media par `/scan` karo aur score dekho, phir neeche wale variables se limit badlo.
- Models `docker build` ke time download hote hain (`fetch_models.py`), checksum se verify hote hain; pehli baar `./update.sh` thoda time lega.

## AI moderation (optional)

Do tarike hain — **free local model** (apne server par) ya **Claude API** (paid, zyada samajhdar).
Dono ho to local wala chalega.

### Free: apne server par open-source model

Koi API key nahi, koi per-message kharcha nahi — model [llama.cpp](https://github.com/ggml-org/llama.cpp)
ke official server image mein, alag container mein chalta hai.

```bash
cd ~/edit-guard-bot && ./ai-local.sh
```

| Command | Model | Download | RAM | Speed (4 core CPU, andaza) |
| --- | --- | --- | --- | --- |
| `./ai-local.sh` | Qwen3.5 2B | 1.3 GB | ~2 GB | ~1–3 s / message |
| `./ai-local.sh smart` | Qwen3.5 4B | 2.7 GB | ~3.5 GB | ~3–6 s / message |
| `./ai-local.sh gemma` | Gemma 4 E2B (Google) | 3.1 GB | ~3.5 GB | ~2–4 s / message |
| `./ai-local.sh off` | band | | | |

- Chhote models galti zyada karte hain, isliye local AI **sirf pakka ho tab** action leta hai.
- Bahut messages aa jaaye to pehle normal baatein chhodta hai (suspicious wale padhta rehta hai);
  60 second se purana message skip.
- GPU ho to llama.cpp ka CUDA image use ho sakta hai — 10x+ tez.
- Models exact version + checksum se download hote hain (`llm-models/` folder).

### Paid: Claude API

Regex filters sirf wahi pakadte hain jo pehle se likha hai. AI naye tarike bhi samajhta hai —
`c!!p r;;p`, ghuma-phira ke likha promotion, "frndship karogi?" jaisa girl hunting.

#### AI kaise faisla karta hai (local aur Claude dono)

- **AI faisla karta hai, words nahi:** AI on ho to word filters (promo, dmbait, sexual, badwords...) khud
  kuch delete nahi karte — sirf message ko AI ke paas bhejte hain. AI poora message (aur jis message ka
  reply hai wo bhi) padh ke samajhta hai ki banda kya keh raha hai, phir decide karta hai. Sirf ye cheezein
  bina AI ke turant hat ti hain: dusre group/channel ke link, phone number, aur bacchon wale abuse material ke ad.
- **Baaki messages:** jo message "suspicious" lagta hai (buy/sell, dm, girl, video, link, number,
  @username, `c!!p` jaise chhupe shabd...) wo bhi AI padhta hai. Sirf likha hua text jaata hai (file ka naam nahi).
- **Saza:** AI batata hai kaunsi category hai (promo, dmbait, sexual...) — group ki usi category ki
  setting lagti hai, lekin **AI sirf message delete karta hai** — ban/mute/warn kabhi nahi
  (`AI_MAX_ACTION=warn` se badal sakte ho).
- **Scam/promotion = ban:** sirf ek exception — jab **Claude confirm kare** (high confidence) ki message
  promotion/scam hai (USDT/crypto scheme, paid group, "earning" ad...), to banda **ban** hota hai taaki spam
  account wapas na aaye. Sirf local model ke kehne par kabhi ban nahi. Galti lage to log channel ki post
  par **Lift ban** dabao. `AI_BAN=` (khaali) se ye band; `AI_BAN=promo,sexual` se aur categories.
- **Saboot chahiye:** AI ki category tabhi maani jaati hai jab message mein us type ke shabd hon — promo ke
  liye sell/buy/price/dm/@id/link..., DM bait ke liye dm/msg/call/girl..., incest ke liye family wale shabd.
  "dusre account se chal ni rha" jaise normal message par AI galti se "promo" bole to bhi kuch nahi hota.
- **Gaali par kuch nahi:** gaali, gande shabd, sexual gaali/mazak AI ke liye "none" hain. `sexual` sirf asli
  maang ke liye hai — paise lekar sex, nudes, sex video call, flash. AI on ho to `/badwords` aur `/gaali` word
  filters bhi kuch delete nahi karte; sakht word filter chahiye to `/ai off`.
- **AI jawab na de** (server band, bahut busy, daily limit) to normal filters pehle ki tarah kaam karte hain
  (gaali filters chhod ke).
- **Pakka ho tab hi:** "high" confidence = poori saza, "medium" = sirf warn, "low" = kuch nahi.
- **Speed:** AI background mein chalta hai, baaki bot slow nahi hota. Ek message ~1–3 second.
- **`/report`** wale message bhi AI dekhta hai (suspicious na lage tab bhi). **`/check text`** filters aur AI dono ki raay dikhata hai.
- **`/ai on` / `/ai off`** — group mein band/chalu; `/ai` se aaj ke checks dikhte hain.
- **Privacy:** suspicious messages ka text, bhejne wale ka naam aur reply wala text Anthropic ke API par jaata hai.

**Chalu karna:** [console.anthropic.com](https://console.anthropic.com) par API key banao (credit chahiye),
phir VPS par (key chat mein kabhi mat bhejo, sirf terminal mein):

```bash
cd ~/edit-guard-bot && read -rsp "Anthropic API key: " K && echo "ANTHROPIC_API_KEY=$K" >> .env && unset K && chmod 600 .env && echo && ./update.sh
```

**Kharcha (sirf Claude):** default model `claude-opus-5-5` (~$0.005 ek check), `AI_DAILY_LIMIT=500` →
zyada se zyada ~$2.5/din. Sasta chahiye to `.env` mein `AI_MODEL=claude-haiku-5-5` (~40x sasta, thoda kam samajhdar).

### Sabse accha + sasta: local + Claude saath mein

`./ai-local.sh` **aur** Claude key dono set ho to bot apne aap dono milake chalata hai:

1. Free local model saare suspicious messages padhta hai.
2. Jo message wo delete karna chahe (aur usme us category ke shabd hon), sirf wahi Claude Opus 5.5 ko
   "second opinion" ke liye jaata hai. Claude "none" bole to kuch nahi hota.
3. Claude na mile (credit khatam, daily limit, internet issue) to local model ka faisla chalta hai,
   lekin sirf tab jab wo pakka ("high") ho.

Isse Claude din mein sirf kuch dozen baar puchha jaata hai (~$0.005 ek baar) → aam taur par $0.1–0.5/din.
`AI_DAILY_LIMIT` (default yahan `150`) se zyada kabhi nahi → zyada se zyada ~$0.75/din.
Sirf wahi messages Anthropic ko jaate hain jinhe local model delete karna chahta hai.

**Ek baar ka budget:** Console mein credit ek baar kharido (jaise $50) aur **auto-reload band rakho** —
credit khatam hote hi Claude ruk jaata hai, bot local model se chalta rehta hai, aur kabhi apne aap
paisa nahi katega.

## Music player (/play, /vplay) — optional

`./music.sh` [TgMusicBot](https://github.com/AshokShau/TgMusicBot) (GPL-3.0) ko isi VPS par
**alag bot** ki tarah chalata hai — apne container, apne MongoDB ke saath. Edit-guard bot pe koi
asar nahi padta.

Chahiye:
1. **Naya bot token** — @BotFather se ek naya bot banao (ek token do programs share nahi kar sakte).
2. **API_ID / API_HASH** — https://my.telegram.org → API development tools.
3. **Assistant account** — ek *spare* Telegram account (number). Yahi voice chat join karke gaana
   bajata hai. Login VPS par hi hota hai; session string kisi third-party bot se mat banwao.
4. **OWNER_ID** — apni numeric Telegram id (@userinfobot se).

```bash
./music.sh setup     # sab poochta hai, assistant login (OTP), build + start
./music.sh logs      # live logs
./music.sh update    # naya build / restart
./music.sh off       # music bot band (data rehta hai)
```

Phir music bot ko group mein admin banao, voice chat start karo, aur `/play song ka naam` ya
`/vplay ...` bhejo. Sab secrets `music/.env` mein rehte hain (git mein nahi jaata).

Dhyan do: video (`/vplay`) CPU khaata hai — local AI ke saath 4-core VPS par audio zyada smooth
rahega. YouTube kabhi-kabhi VPS IPs block karta hai; tab `COOKIES_URL` chahiye (sirf throwaway
Google account ki cookies, kabhi commit mat karna).

## Environment variables

| Variable | Default | Matlab |
| --- | --- | --- |
| `BOT_TOKEN` | — | BotFather ka token (zaroori) |
| `DB_PATH` | `bot.db` | SQLite file ka path |
| `NSFW_THRESHOLD` | `0.5` | NudeNet ki sensitivity (kam = zyada strict) |
| `NSFW_MODEL_MIN` | `0.8` | Porn classifier ki limit (0–1, zyada = kam strict) |
| `NSFW_CORROBORATE` | `0.5` | NudeNet hit ke saath classifier ka kam se kam score |
| `CLIP_GORE` / `CLIP_DRUGS` | `0.6` | Gore / drugs ki limit |
| `CLIP_GORE_SIM` / `CLIP_DRUGS_SIM` | `0.30` / `0.28` | Photo description se kitni milni chahiye (zyada = kam strict) |
| `ANTHROPIC_API_KEY` | — | AI moderation ke liye (na ho to AI band) |
| `AI_MODEL` | `claude-opus-5-5` | AI model (`claude-haiku-5-5` = sasta) |
| `AI_DAILY_LIMIT` | `500` (Claude) / `150` (local + Claude) / no limit (local) | Din mein zyada se zyada kitne Claude checks (kharcha limit) |
| `AI_MODE` | `suspicious` | `all` = har text message AI ko |
| `AI_MAX_ACTION` | `delete` | AI zyada se zyada kya kar sakta hai (`delete` / `warn` / `mute` / `ban`) |
| `AI_BAN` | `promo` | In categories mein Claude-confirmed (high confidence) message = ban (khaali = band) |
| `AI_MIN_CONFIDENCE` | `medium` (Claude) / `high` (local) | `high` = sirf pakka ho tab action |
| `LOCAL_AI_URL` / `LOCAL_AI_MODEL` | — | `./ai-local.sh` khud set karta hai |
| `MEDIA_SPAM_LIMIT` | `4` | Itne explicit/gore media 10 minute mein = ban (`0` = band) |
| `STICKER_CLIP` | `0.3` | Sticker tabhi explicit maana jayega jab CLIP bhi itna porn samjhe (anime/cartoon galat pakadne se bachata hai) |

## Notes

- Settings, warnings, blocklist aur pending deletions SQLite mein save hote hain; restart ke baad bhi timers chalte rehte hain.
- Bot ke apne messages 1 minute baad hat jaate hain (panel aur help 5 minute). Samay `/settings` → Housekeeping se badlo; report cards tab tak rehte hain jab tak admin action na le.
- `/purgeuser` sirf wahi messages hata sakta hai jo bot ne pichhle 48 ghante mein dekhe hain.
- Rules `automod.py` mein hain; `python test_automod.py` se test karo.
- Media detection 100% perfect nahi hai — animated (.tgs) stickers ka sirf thumbnail scan hota hai, aur bahut chhoti ya dhundli cheezein chhoot sakti hain.
- Bot copyrighted content ko khud nahi pehchaan sakta; locks aur blocklist se aap tay karte ho kya rokna hai.
