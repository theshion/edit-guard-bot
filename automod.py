"""Text classifier for the auto-moderation filters.

Pure functions only (no Telegram, no database) so the rules can be tested against
exported chats. Each rule belongs to a category and is either "strong" (confident
enough for the category's full action, e.g. a ban) or "weak" (worth removing, but
only ever answered with a warning).

Written for Hinglish group chats: Latin-script Hindi, English and some Devanagari.
"""
import re
import unicodedata
from dataclasses import dataclass

STRONG, WEAK = 2, 1

# Category -> (label, default action). Actions: off, delete, warn, mute, ban.
CATEGORIES = {
    # Text is only ever deleted by default; bans are reserved for explicit media that
    # NudeNet confirms (see explicit_strike in bot.py). Admins can still pick harsher
    # actions per filter (/promo ban, ...).
    "promo": ("Promotion & scams", "delete"),
    "dmbait": ("DM baiting", "delete"),
    "incest": ("Incest content", "delete"),
    "cuckold": ("Cuckold content", "delete"),
    "sexual": ("Sexual requests", "delete"),
    "badwords": ("Dirty English words", "delete"),
    "abuse": ("Hindi maa-behen gaali", "off"),
    "phone": ("Phone numbers", "delete"),
}
ACTIONS = ("off", "delete", "warn", "mute", "ban")
ACTION_RANK = {a: i for i, a in enumerate(ACTIONS)}


@dataclass
class Hit:
    category: str
    strength: int
    rule: str


# ------------------------------------------------------------- normalising
_ZERO_WIDTH = re.compile("[​-‏⁠-⁤﻿­]")
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "$": "s", "@": "a"})
_SPACED = re.compile(r"\b(?:[a-z][ .\-_*]){2,}[a-z]\b")
_INNER_JUNK = re.compile(r"(?<=[a-z])[*.\-_'`~|!;]+(?=[a-z])")
_REPEAT = re.compile(r"(.)\1{2,}")


def base_text(text: str) -> str:
    """Lower-case, fold fancy Unicode letters (𝓓𝓮𝓿 -> dev), drop invisible characters."""
    text = unicodedata.normalize("NFKC", text or "")
    return _ZERO_WIDTH.sub("", text).casefold()


def normalize(text: str) -> str:
    """Undo common filter-dodging: s3x, p.o.r.n, c u c k, seeeex."""
    t = base_text(text)

    def leet(m):
        return m.group().translate(_LEET)

    # digits/symbols count as letters only inside a word (keeps "10m", "@user" readable)
    t = re.sub(r"(?<=[a-z])[013457$@]+(?=[a-z])|(?<=[a-z])[013457$]+\b|\b[013457$@]+(?=[a-z]{2})", leet, t)
    t = _INNER_JUNK.sub("", t)
    t = _SPACED.sub(lambda m: re.sub(r"[ .\-_*]", "", m.group()), t)
    t = _REPEAT.sub(r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def _alt(words: str) -> str:
    return "(?:" + "|".join(words.split()) + ")"


# --------------------------------------------------------------- vocabulary
FAMILY = _alt(
    r"mom mommy mummy mumy mumma mama maa maaa ma mother mata ammi amma "
    r"sister sis sisters behen bahen behan bahan bhen bhn didi di "
    r"bhabhi bhabi bhabhiji chachi mami mausi masi bua "
    r"beti daughter bete beta son "
    r"papa dad father pitaji abbu bhai bhaiya brother cousin saali sali devar jija"
)
STEP = r"step\s?(?:mom|mother|sis|sister|bro|brother|son|dad|daughter)"
MINE = _alt(r"meri mera mere my sagi sage saga real own khud\s?ki")
# "apni maa ..." is normally aimed at the listener (a gaali), so it only counts as
# incest when the speaker is clearly the subject ("maine apni ...").
REFLEXIVE = _alt(r"apni apna apne")
I_DID = _alt(r"maine mene maine\sne main\sne mai\sne i")
YOURS = _alt(r"teri tera tere tumhari tumhara tumhare tumari your ur uski uska uske iski iska iske unki apni apna apne")
ACT = (
    r"(?:sex\w*|chudai|chud(?:wa|va|wat|vat)\w*|chud(?:ti|ne|na|i)\b|chod(?:a|na|ta|ti|te|unga|ungi|ega|egi|ke)\b"
    r"|pel(?:a|na|ta|ti|te|unga|ega|wa|wao)\b|fuck\w*|lund|lun\b|choot|chut\b|boobs?|tits|nangi|naked|nude\w*"
    r"|horny|blowjob|hump\w*|ras\s?leela|maze\s?le\w*|maje\s?le\w*)"
)
GIRLS = _alt(
    r"girl girls gurl gurls ladki ladkiya ladkiyan ladkiyon ladkiyo ldki ldkiya ldkiyan ladies lady "
    r"female females woman women bhabhi bhabhiyan aunty aunties housewife housewives bandi bandiya"
)
FUN = _alt(
    r"fun masti mazze maze maje mazaa maza hot horny sexy sex nude nudes naughty enjoy satisfy satisfaction "
    r"secret private\s?show cam vc video\s?call vcall sugar\s?daddy relationship timepass"
)
NEG = r"(?:mat|mt|na|nahi|nhi|nai|ni|don'?t|dont|do\s?not|not|never|band)"

DM = r"(?:dm|d\s?m|pm|inbox|ib|personal\s?(?:chat|msg|message|me|mai|mein|pe|par)|privately|private\s?(?:chat|msg|message|me|mai|mein|pe|par))"
INVITE = _alt(
    r"karo kro kr krdo kardo krna karna karlo krlo kijiye kariye aao ao aaja aajao aa\s?jao aa\s?jana "
    r"for plz pls please now fast available open anyone anybody koi message msg text ping"
)
FIRST_PERSON = _alt(r"mujhe muje mujhko mjhe mujh mere mera me my")


def _compile(rules):
    return [(cat, strength, name, re.compile(rx)) for cat, strength, name, rx in rules]


RULES = _compile([
    # ---------------------------------------------------------------- incest
    ("incest", STRONG, "incest word", r"\bincest\w*|\btaboo\s?(?:sex|family|story|stories|group|video|vid|chat|rp)"),
    ("incest", STRONG, "step-family", rf"\b{STEP}"),
    ("incest", STRONG, "family pairing", r"\b(?:mom|mother|maa|mummy)\s?(?:and\s|&\s|or\s)?(?:son|beta|bete)\b.*\b(?:sex|chud\w*|fuck\w*|rp|roleplay|story|kahani|video|vid|scene|real|fantasy)"),
    ("incest", STRONG, "family pairing", r"\b(?:bhai|brother|bro)\s?(?:and\s|&\s)?(?:behen|bahen|behan|sister|sis)\b.*\b(?:sex|chud\w*|fuck\w*|rp|roleplay|story|kahani|video|vid|scene|real|fantasy)"),
    ("incest", STRONG, "family + sex", rf"\b(?:sex|chudai|fuck\w*|rp|roleplay|fantasy)\s?(?:with|wit|w)\s?(?:my\s|meri\s|apni\s)?{FAMILY}\b"),
    ("incest", STRONG, "own family + sexual act", rf"\b{MINE}\s(?:\w+\s){{0,2}}?{FAMILY}\b.*{ACT}"),
    ("incest", STRONG, "own family + sexual act", rf"{ACT}.*\b{MINE}\s(?:\w+\s){{0,2}}?{FAMILY}\b"),
    ("incest", STRONG, "own family + sexual act", rf"\b{I_DID}\b.*\b{REFLEXIVE}\s(?:\w+\s){{0,2}}?{FAMILY}\b.*{ACT}"),
    ("incest", STRONG, "family group", r"\b(?:family|ghar)\s?(?:sex|fun|chudai|incest|taboo)\b"),
    ("incest", STRONG, "devanagari", r"(?:मेरी|अपनी|सगी)\s?(?:माँ|मां|मम्मी|बहन|बहिन|दीदी|भाभी|बेटी).*(?:चुद|चोद|सेक्स|पेल)"),

    # --------------------------------------------------------------- cuckold
    ("cuckold", STRONG, "cuckold word", r"\bcuck(?:old\w*|son|y|ie|quean|s)\b|\bhot\s?wife\b|\bhotwife\w*"),
    ("cuckold", STRONG, "self-declared cuck", r"\b(?:i\s?am|i'?m|me|mai|main|m)\s(?:a\s|ek\s|to\s)?cuck\b|\bcuck\s(?:hu|hoon|here|male|husband|hubby|bf|boy)\b"),
    ("cuckold", STRONG, "bull", r"\bbulls?\s(?:here|available|for|dm|needed|wanted|chahiye|male)\b|\b(?:male|single|indian)\s?bull\b"),
    ("cuckold", STRONG, "wife sharing", r"\b(?:wife|biwi|bibi|patni|gf|girlfriend|bandi)\s?(?:shar\w*|swap\w*|exchange|exchang\w*)\b"),
    ("cuckold", STRONG, "wife sharing", rf"\b{MINE}\s(?:wife|biwi|bibi|patni|gf|girlfriend|bandi|ghar\s?wali)\s?(?:ko|ke\s?sath)\s(?:\w+\s){{0,2}}?(?:chod\w*|pel\w*|chud\w*|share|fuck\w*|maze|maje|sex)"),
    ("cuckold", STRONG, "couple swap", r"\bcouples?\s?(?:swap\w*|exchange|fun|sharing|share)\b|\b(?:threesome|3some|mfm|fmf)\b"),
    ("cuckold", WEAK, "cuck", r"\bcuck\b"),

    # ---------------------------------------------------------------- DM bait
    ("dmbait", STRONG, "girls to DM", rf"\b{GIRLS}\b[^.?!\n]{{0,25}}\b{DM}\b(?!\s?(?:\w+\s)?{NEG}\b)"),
    ("dmbait", STRONG, "DM for girls/fun", rf"\b{DM}\b(?!\s?(?:\w+\s)?{NEG}\b)[^.?!\n]{{0,30}}\b(?:{GIRLS}|{FUN})\b"),
    ("dmbait", STRONG, "girls only", rf"\b(?:{DM}|msg|message|text|ping|baat|bat|chat)\b[^.?!\n]{{0,15}}\bonly\s{GIRLS}\b|\bonly\s{GIRLS}\b[^.?!\n]{{0,15}}\b(?:{DM}|msg|message|text|ping)\b"),
    ("dmbait", STRONG, "personal chat pitch", r"\bcomfortable\b.*\b(?:personal|private)\s?(?:chat|msg|message)|\b(?:personal|private)\s?(?:chat|msg|message)\b.*\bcomfortable\b"),
    ("dmbait", WEAK, "asks for DMs", rf"\b{FIRST_PERSON}\s(?:\w+\s)?{DM}\b(?!\s?(?:\w+\s)?{NEG}\b)\s?(?:{INVITE}|$)|\b{DM}\sme\b(?!\s?(?:\w+\s)?{NEG}\b)\s?(?:{INVITE}|$)|^{DM}\s(?:me|karo|kro|kr|aao|aa\s?jao|for|anyone|koi)\b"),
    # Hunting for girls: "any girl from Gujarat", "koi ladki hai kya", "any female online"
    ("dmbait", WEAK, "girl hunting", rf"\b(?:any|anyy|koi|koii|is\s?there\s?any|are\s?there\s?any)\s(?:\w+\s)?{GIRLS}\b(?:\s(?:from|frm|here|online|on|in|of|se|hai|h|he|ho|hain|yaha|yahan|idhar|available|avl|single|alive|awake|jaagi|jagi|wanna|want|interested|for)\b|\s?\?|\s*$)"),
    ("dmbait", WEAK, "tell in DM", rf"\b(?:{DM}|msg|message|text|ping)\s(?:me|kar|karo|kro|kr)\b[^.?!\n]{{0,15}}\b(?:i\s?will|i'?ll|will|batata|bataunga|bataungi|bata\s?dunga|bata\s?dungi|btata|btaunga|btaungi|bta\s?dunga|bataun|btau)\b"),
    ("dmbait", WEAK, "asks for DMs", rf"\bkoi\s(?:\w+\s)?{DM}\s?(?:karo|kro|kr|karlo|krlo|kare|kre|karega|aao)\b"),

    # -------------------------------------------------------- promotion / scam
    ("promo", STRONG, "bio link", r"\b(?:bio|profile)\s?(?:me|mein|mai|main|pe|par|ke|ki|m)?\s?(?:link|jao|jaao|dekho|check|visit)|\b(?:link|links)\s?(?:in|on)\s?(?:my\s)?(?:bio|profile)|\bcheck\s(?:my\s)?(?:bio|profile)\b"),
    ("promo", STRONG, "join my group", r"\bjoin\s(?:my|mera|mere|meri|our|hamara|humara|hamare|this|new|the)\s(?:\w+\s)?(?:group|gc|channel|chanel|grp)\b|\b(?:my|mera|mere|meri|our|hamara|humara|new)\s(?:\w+\s)?(?:group|gc|channel|chanel|grp)\s(?:join|me\saao|mai\saao|mein\saao|me\sadd|mai\sadd)"),
    ("promo", STRONG, "everyone join", r"\b(?:sab|sabhi|sabko|subhi|sb|everyone|everybody|all|guys|dosto|doston|friends|log)\b[^.?!\n]{0,20}\b(?:group|gc|channel|grp)\b[^.?!\n]{0,15}\b(?:join|add\s?ho|aa\s?jao|aajao)"),
    ("promo", STRONG, "link via DM", r"\b(?:group|gc|channel|link)\b[^.?!\n]{0,15}\b(?:dm|pm|inbox|ib|personal)\b(?:\s(?:me|mai|karo|kro|aao|lo))?|\blink\s?(?:ke\s?liye|chahiye\s?(?:to|toh))\s?(?:dm|pm|inbox|msg|message)"),
    ("promo", STRONG, "girls add", rf"\b{GIRLS}\s(?:add|join)\s(?:kro|karo|kr|ho|krdo)\b.*\b{FUN}\b"),
    ("promo", STRONG, "earning scam", r"\b(?:usdt|crypto\s?(?:earning|profit|signal)|bitcoin\s?(?:earning|profit)|forex\s?signal|trading\s?(?:signal|profit)|paisa\s?kamao|paise\s?kamao|earn\s?money|earning\s?(?:bot|app|website|platform)|daily\s?(?:income|earning|payment|profit)|refer\s?(?:and|&)\s?earn|investment\s?plan|double\s?your\s?money)\b"),
    ("promo", STRONG, "job offer", r"\b(?:part\s?time|work\s?from\s?home|online|task|typing|data\s?entry)\s?(?:job|work|kaam)\b.*\b(?:karega|krega|karegi|kregi|karoge|kroge|chahiye|available|hiring|join|dm|contact|interested|intrested|boys?|girls?)"),
    ("promo", WEAK, "job offer", r"\b(?:part\s?time|work\s?from\s?home|task)\s?(?:job|work)\b"),
    ("promo", STRONG, "paid work offer", r"\b(?:work|kaam|task|job)\b.{0,25}\b(?:\d{3,}|₹\s?\d+)\s?(?:dunga|dungi|milega|milenge|per\s?day|daily|rs|rupees?|rupay\w*)|\b(?:\d{3,}|₹\s?\d+)\s?(?:dunga|dungi)\b.{0,25}\b(?:work|kaam|task|krega|karega|karegi)\b"),
    ("promo", STRONG, "selling", r"\bredeem\s?codes?\b|\bgift\s?cards?\b\s?(?:available|sale|sell)|\bgoogle\s?(?:cloud|play)\b.{0,40}\b(?:work|available|website|offer|sale|krega)\b|\blimited\s?(?:time\s)?offer\b|\b(?:for|on)\s?sale\b|\bpaid\s?(?:promo\w*|service|shoutout)|\b(?:followers|likes|views|subscribers)\s?(?:buy|sale|sell|sasti|sasta|cheap|available)\b|\b(?:satta|betting\s?(?:app|id|tips)|casino|1xbet|aviator\s?(?:game|hack|predictor))\b"),
    ("promo", STRONG, "account services", r"\b(?:insta\w*|ig|tg|telegram|whatsapp|wp|wa|snap\w*|fb|facebook|twitter|discord|youtube|yt)\s(?:account\s|acc\s|id\s|ids\s|channel\s)?(?:removals|recoveries|unbans|takedowns|(?:recovery|unban|ban|removal|report\w*|takedown|hacking)\s?services?)\b|\b(?:doing|providing|offering|we\s?do|i\s?do)\b.{0,40}\b(?:removals|recoveries|unbans|takedowns|mass\s?reports?|hacking|hacks)\b|\bip\s?(?:ban\s?)?(?:fix|unban)\b.{0,30}\b(?:available|avl|service|dm|lmk|price|done|ho\s?jayega|hojayega|karta|krta|karte|krte)\b"),
    ("promo", STRONG, "virtual numbers", r"\b(?:virtual|fake|otp|foreign)\s?(?:numbers?|nos?|num)\b.{0,40}\b(?:lifetime|available|avl|sale|sell\w*|price|rate|cheap|sasta|sasti|dm|lmk|buy|stock)\b|\b(?:sell\w*|buy|lifetime|cheap|sasta|sasti)\b.{0,30}\b(?:virtual|fake|otp|foreign)\s?(?:numbers?|nos?|num)\b"),
    ("promo", STRONG, "middleman deal", r"\b(?:mm|middle\s?man|escrow)\s(?:accept\w*|available|allowed|only|use\w*|ok)\b|\btrusted\s(?:mm|middle\s?man|escrow)\b|\b(?:any|your|via)\s(?:mm|middle\s?man|escrow)\s(?:accept\w*|ok|allowed|available|chalega|chalta)\b"),
    ("promo", STRONG, "seller contact", r"\b(?:lmk|contact|deal\w*|seller|owner|buy|order|price|dm|pm|inbox)\s*(?::-|:|-|=|➜|→|👉|⤵️|⬇️)+\s*@\w{4,}|\b(?:selling|reseller|seller)\b.{0,40}\b(?:accounts?|accs?|ids?|numbers?|methods?|courses?|panels?|followers|tools?)\b"),
    ("promo", STRONG, "adult content", r"\b(?:18\s?\+|18\s?plus|adult|nsfw|xxx|desi|mms|leak(?:ed)?|private|nude|nangi|hot|sexy)\s?(?:content|contant|conten|kontent|contents|videos?|vids?|vdo|vdos|clips?|collection|pics?|photos?|material|stuff|links?|mms)\s?(?:available|avl|avlbl|availabl\w*|for\s?sale|sale|sell\w*|dm|pm|lmk|cheap|milega|milenge|lelo|le\s?lo|chahiye\s?(?:to|toh)|wanted|h|hai|he)\b|\b18\s?\+\s?(?:group|gc|grp|channel|link|links|content|contant|videos?|vids?|stuff|collection)\b|\b(?:sell|selling|bech\w*)\b.{0,20}\b(?:nudes?|videos?|vids?|pics?|content|mms)\b"),
    ("promo", STRONG, "adult service", r"\b(?:show|session|service|services|vc|video\s?call)\s?(?:available|avl)\b|\bpaid\s?(?:vc|video\s?call|show|chat)\b|\b(?:tango|onlyfans|stripchat|chaturbate|livejasmin|of)\s?(?:link|id|account|subscribe|sub)\b|\b(?:subscribe|join|follow)\s(?:my\s)?(?:onlyfans|tango|stripchat)\b"),
    ("promo", STRONG, "child abuse material", r"\b(?:child|chld|cp|kids?|underage|minor|rape|rap|teen)\w*\b.{0,25}\b(?:porn\w*|pon|prn|mms|xxx|nude\w*)|\b(?:porn\w*|pon|prn|mms|xxx)\b.{0,25}\b(?:child|chld|cp|underage|minor|rape)\b|\b(?:child|chld|cp|underage|minor|rape)\w*\b.{0,25}\b(?:vid\w*|video\w*|collection|content|link)\b.{0,30}\b(?:dm|pm|sale|buy|price|available|link|join)\b"),
    ("promo", STRONG, "abuse material", r"\b(?:buy|sell\w*|bech\w*|kharid\w*|want|wants|chahiye|available|avl|dm|price)\b.{0,30}\b(?:cp|c\s?p|child\w*|kids?|minor\w*|underage|rape\w*|rp|r\s?p)\b.{0,20}\b(?:vid\w*|video\w*|vdo\w*|mms|content|collection|clips?|links?|pics?)\b"),
    ("promo", STRONG, "selling accounts", r"\b(?:buy|sell\w*|bech\w*|kharid\w*)\b.{0,25}\b(?:telegram|tg|insta\w*|ig|whatsapp|wp|fb|facebook|gmail|discord|snap\w*)\s?(?:accs?|accounts?|ids?)\b"),
    ("promo", WEAK, "adult platform", r"\b(?:tango|onlyfans|stripchat|chaturbate|livejasmin)\b|\bfree\s?premium\b"),
    ("promo", STRONG, "contact me privately", r"\b(?:contact|text|message|msg|dm|ping)\s(?:me\s)?(?:privately|in\s?private|for\s?(?:more|details|info|price|rate|rates|deal))\b|\bfor\s?more\s?(?:info|details)\b.*\b(?:contact|dm|pm|msg|message|text)\b"),
    ("promo", STRONG, "message me for profit", r"\b(?:message|msg|text|dm)\s?(?:kro|karo|kr|me)\b.*\bfayd\w*|\bfayd\w*\b.*\b(?:message|msg|text|dm)\s?(?:kro|karo|kr)\b"),
    ("promo", STRONG, "bot referral", r"\b(?:bot|app|website)\b.{0,30}\b(?:try|join|use)\s?(?:kro|karo|kroge|karoge|karo\s?na)\b.*\b(?:free|premium|reward|earn\w*|girls?|gender)\b"),
    ("promo", WEAK, "join request", r"\b(?:join|subscribe|follow)\s(?:my|mera|meri|our|hamara)\s(?:insta|instagram|youtube|yt|channel|page|account|id)\b"),

    # ------------------------------------------------------------------ sexual
    ("sexual", STRONG, "explicit request", r"\b(?:nudes?|porn\w*|xxx|sex\s?chat|sexting|sext|horny|blowjob|handjob|masturbat\w*|muth\s?(?:mar|maar)\w*)\b"),
    ("sexual", STRONG, "explicit talk", r"\b(?:chudai|chud(?:wa|va)\w*|lun\s?(?:lo|loge|logi|lena|legi|chus\w*)|dick\s?(?:pic|pics|photo|rate))\b"),
    ("sexual", STRONG, "explicit media ask", r"\b(?:send|bhej\w*|dikha\w*|show)\s(?:\w+\s)?(?:nude\w*|nangi|nanga|boobs?|body|pics?\s?(?:without|bina))|\b(?:nangi|sexy|hot)\s(?:pic|pics|photo|photos|video|vid|vc|video\s?call)\b|\bm\d{2}\s?horny\b"),
    ("sexual", STRONG, "flashing", r"\b(?:lemme|lmme|let\s?me|i\s?(?:will|wanna|want\s?to|can|could|ll)|i'?ll|shall\s?i|should\s?i|can\s?i|mai|main|me)\s(?:flash|expose\s?(?:myself|my\s?self|my\s?body))\b|\bflash\s?(?:u|you|ya|yu|tujhe|tumhe|tumko|tujhko|aapko|apko|tereko|tuje)\b|\b(?:dick|lund|lun|cock)\s?flash\w*"),
    ("sexual", STRONG, "devanagari", r"(?:चुदाई|चूत|लंड|सेक्स|नंगी|पोर्न)"),

    # ------------------------------------------------------------------- abuse
    ("abuse", STRONG, "maa-behen gaali", r"\b(?:madarchod\w*|maderchod\w*|madharchod\w*|behenchod\w*|bhenchod\w*|behnchod\w*|bahenchod\w*|tmkc|mkc|tbkc|motherfucker\w*|sisterfucker\w*|maa\s?ki\s?(?:chut|choot|aankh)|maa\s?chud\w*|maiya\s?chud\w*|behen\s?(?:ke|ki)\s?(?:lode|lund|chut|laude)|maa\s?ke\s?(?:lode|laude))"),
    ("abuse", STRONG, "family gaali", rf"\b{YOURS}\s(?:\w+\s){{0,2}}?(?:{FAMILY})\b.*\b(?:{ACT}|randi\w*|raand|rand\b|gaand|gand\b|ki\s?chut|bhosd\w*)"),
    ("abuse", STRONG, "slur", r"\b(?:randi\w*|raand|randwa|randibaaz|bhosd\w*)\b"),
    ("abuse", STRONG, "devanagari", r"(?:मादरचोद|बहनचोद|भोसड|रंडी|भड़वा|भडवा)"),

    # ---------------------------------------------------- dirty English words
    # Only the really filthy ones; everyday "fuck"/"wtf" and Hindi swearing are left alone.
    ("badwords", STRONG, "dirty word", r"\b(?:pus+y|pus+ies|cunt\w*|cock(?:s|sucker\w*)?|dick(?:s|head\w*)?|motherfuck\w*|fucker\w*|whore\w*|slut\w*|rap(?:e|ed|es|ing|ist\w*)|blowjob\w*|handjob\w*|cumshot\w*|anal|boobs?|boobies|tits|titties|nudes?|porn\w*)\b"),
])

_CATEGORY_ORDER = list(CATEGORIES)

# ----------------------------------------------------------- phone numbers
# Digits with spaces, dots, dashes or brackets between them: "063943 66268", "+91 98765-43210".
_DIGIT_RUN = re.compile(r"\+?\d(?:[\s.\-()/]{0,3}\d){8,15}")
_MOBILE = re.compile(
    r"(?:91|0)?[6-9]\d{9}"      # India (and Nepal's 97x/98x)
    r"|(?:92|0)3\d{9}"          # Pakistan
    r"|(?:880|0)1[3-9]\d{8}"    # Bangladesh
)
_TG_ID = re.compile(r"\b(?:id|uid|user\s?id|chat\s?id|tg\s?id)\b")
_KEYCAP = re.compile("[\ufe0f\u20e3]")
_PHONE_CONTEXT = re.compile(
    r"\b(?:call\w*|cal|kol|whatsapp|whtsapp|watsapp|wp|wa|imo|signal|sms|text|msg|message|contact|ping|"
    r"number|numbr|no|num|mob(?:ile)?|ph(?:one)?|personal|private|baat|bat|dm)\b"
)


def phone_number(text: str):
    """The first phone number in the text (digits only), or None."""
    t = _KEYCAP.sub("", base_text(text))
    for m in _DIGIT_RUN.finditer(t):
        raw = m.group()
        digits = re.sub(r"\D", "", raw)
        if "00000" in digits or len(set(digits)) <= 2:  # amounts like 7000000000, 9999999999
            continue
        if raw.startswith("+") and 10 <= len(digits) <= 14:
            return digits
        # A bare 10-digit number next to "id" is a Telegram user id, not a phone.
        if len(digits) == 10 and raw.isdigit() and _TG_ID.search(t):
            continue
        # The run may carry extra digits after the number ("98765 43210 2 baje"):
        # try it whole, then cut at each separator.
        acc = ""
        for part in re.split(r"[^\d]+", raw):
            acc += part
            if _MOBILE.fullmatch(acc):
                return acc
        if _MOBILE.fullmatch(digits[:12]) or _MOBILE.fullmatch(digits[:11]) or _MOBILE.fullmatch(digits[:10]):
            if len(digits) <= 11:
                return digits
    return None


def _phone_hit(text: str):
    if not phone_number(text):
        return None
    if _PHONE_CONTEXT.search(normalize(text)):
        return Hit("phone", STRONG, "phone number")
    return Hit("phone", WEAK, "phone number")


def classify(text: str) -> list:
    """All rule hits for a message, at most one (the strongest) per category."""
    if not text or text.lstrip().startswith("/"):
        return []
    t = normalize(text)
    best = {}
    for cat, strength, name, rx in RULES:
        if cat in best and best[cat].strength >= strength:
            continue
        if rx.search(t):
            best[cat] = Hit(cat, strength, name)
    phone = _phone_hit(text)
    if phone:
        best["phone"] = phone
    return sorted(best.values(), key=lambda h: _CATEGORY_ORDER.index(h.category))


def resolve(hits, actions: dict):
    """Pick the single strongest action for a message.

    `actions` maps category -> configured action. Weak hits never go beyond a warning.
    Returns (action, hit) or (None, None) when nothing applies.
    """
    chosen, chosen_hit = None, None
    for h in hits:
        action = actions.get(h.category, "off")
        if action == "off":
            continue
        if h.strength == WEAK and ACTION_RANK[action] > ACTION_RANK["warn"]:
            action = "warn"
        if chosen is None or ACTION_RANK[action] > ACTION_RANK[chosen]:
            chosen, chosen_hit = action, h
    return chosen, chosen_hit


# ------------------------------------------------------------------- links
INVITE_LINK = re.compile(
    r"(?:t\.me|telegram\.me|telegram\.dog)/(?:\+|joinchat/)[\w-]+"
    r"|(?:t\.me|telegram\.me|telegram\.dog)/(?!(?:c|s|share|addstickers|addemoji|proxy|socks|iv)\b)([a-z0-9_]{4,})"
    r"|chat\.whatsapp\.com/\w+|wa\.me/\d+|discord\.gg/\w+",
    re.I,
)
MENTION = re.compile(r"(?<![\w@])@([a-z][a-z0-9_]{3,31})\b", re.I)


def invite_links(text: str, own_username: str = "") -> list:
    """Links to other chats -> [(link, public_username or None)].

    A None username means a private invite (t.me/+..., WhatsApp, Discord). Public
    t.me/<name> links come back with the name so the caller can check what it is.
    Links to this chat itself are ignored.
    """
    own = (own_username or "").lower()
    out = []
    for m in INVITE_LINK.finditer(base_text(text)):
        name = m.group(1)
        if name and name.lower() == own:
            continue
        out.append((m.group(), name.lower() if name else None))
    return out


def mentions(text: str) -> list:
    return [m.group(1).lower() for m in MENTION.finditer(base_text(text))]


# ----------------------------------------------------------- sticker packs
NSFW_PACK = re.compile(
    # "fuck" and "horny jail" are everyday meme-pack words, not adult content.
    r"(?:^|[^a-z])(?:nsfw|18\+|xxx|porn\w*|hentai|lewd\w*|nude\w*|naked|horny(?!\s?(?:jail|police|bonk))|boobs?|"
    r"tits|pussy|dick|cock|chudai|nangi|ecchi|r34|rule\s?34|onlyfans|erotic\w*|sex|desi\s?bhabhi)(?:[^a-z]|$)",
    re.I,
)


def nsfw_pack_name(*names: str) -> bool:
    """Sticker pack names/titles that announce adult content."""
    # pack short names end in "_by_<botname>"; split CamelCase ("HotGirlsNSFW")
    parts = [re.sub(r"_by_\w+$", "", n, flags=re.I) for n in names if n]
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", " ".join(parts)).replace("_", " ")
    return bool(NSFW_PACK.search(base_text(text)))
