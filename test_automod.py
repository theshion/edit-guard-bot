"""Quick checks for the auto-moderation rules: python test_automod.py"""
import automod

# (text, expected category or None, expected strength or None)
CASES = [
    # incest
    ("meri sagi behen ko choda maine", "incest", automod.STRONG),
    ("maine apni didi ki chudai ki", "incest", automod.STRONG),
    ("koi incest chat krega", "incest", automod.STRONG),
    ("step sis roleplay anyone", "incest", automod.STRONG),
    ("mom son story bhejo", "incest", automod.STRONG),
    ("family fun group join", "incest", automod.STRONG),
    ("1nc3st lovers", "incest", automod.STRONG),
    ("didi khana bana rahi hai", None, None),
    ("meri mummy ne daanta aaj", None, None),
    ("bhai behen ka pyaar sabse alag", None, None),
    # cuckold
    ("cuckson here dm", "cuckold", automod.STRONG),
    ("c u c k o l d husband", "cuckold", automod.STRONG),
    ("single bull here for couples", "cuckold", automod.STRONG),
    ("wife sharing interested dm", "cuckold", automod.STRONG),
    ("meri wife ko koi chodega", "cuckold", automod.STRONG),
    ("hotwife lovers", "cuckold", automod.STRONG),
    # DM baiting
    ("girls dm me", "dmbait", automod.STRONG),
    ("koi ladki ho to dm karo", "dmbait", automod.STRONG),
    ("dm for fun girls only", "dmbait", automod.STRONG),
    ("ladkiyan inbox aao", "dmbait", automod.STRONG),
    ("Girls dm mat kro kisi ko", None, None),
    ("dm mt kiya kr ladkiyo ko", None, None),
    ("only girls se bt krni h unko", None, None),
    ("fir mere dm me ek link ayega", None, None),
    # promotion
    ("sab log mera group join karo", "promo", automod.STRONG),
    ("join my new group guys", "promo", automod.STRONG),
    ("bio me link hai check karo", "promo", automod.STRONG),
    ("group ki link chahiye to dm karo", "promo", automod.STRONG),
    ("part time job karega koi dm", "promo", automod.STRONG),
    ("usdt earning daily profit", "promo", automod.STRONG),
    ("girls add karo fun karenge", "promo", automod.STRONG),
    ("Doing Instagram removals and recoveries\nTG virtual number for lifetime\nIP fix also available\nLMK :- @Sirvoltx\nAny trusted mm accept", "promo", automod.STRONG),
    ("insta recovery service available", "promo", automod.STRONG),
    ("virtual number available dm", "promo", automod.STRONG),
    ("selling fresh insta accounts cheap", "promo", automod.STRONG),
    ("contact :- @Sellerguy", "promo", automod.STRONG),
    ("escrow accepted", "promo", automod.STRONG),
    ("meri insta id hack ho gayi recover kaise karu", None, None),
    ("kisi ke paas virtual number hai kya", None, None),
    ("any mm se baat hui?", None, None),
    ("bhai dm kar @rahul ko", None, None),
    ("ip fix kaise kare", None, None),
    ("063943 66268personal no. Call anytime am feeling sad", "phone", automod.STRONG),
    ("+91 98765-43210 whatsapp karo", "phone", automod.STRONG),
    ("0300 1234567 pe msg karo", "phone", automod.STRONG),
    ("98765 43210 2 baje call karna", "phone", automod.STRONG),
    ("9876543210", "phone", automod.WEAK),
    ("mera user id 7432167890 hai", None, None),
    ("price 1500 2000 3000", None, None),
    ("otp 482913 mat batana", None, None),
    ("10000000000 rupees", None, None),
    ("18+ contant available", "promo", automod.STRONG),
    ("desi mms available", "promo", automod.STRONG),
    ("18+ group join karo", "promo", automod.STRONG),
    ("add me kashvi lemme flash u", "sexual", automod.STRONG),
    ("can i flash u", "sexual", automod.STRONG),
    ("phone flash kardu kya", None, None),
    ("flash sale aa gayi", None, None),
    ("tu 18+ hai kya", None, None),
    ("new content available on my youtube", None, None),
    ("Any girl from Gujarat ahmedabad 🙂??", "dmbait", automod.WEAK),
    ("Any female from Jammu, J&K", "dmbait", automod.WEAK),
    ("koi ladki hai kya", "dmbait", automod.WEAK),
    ("Msg me I will tell you", "dmbait", automod.WEAK),
    ("any girl can do it", None, None),
    ("didi any girl friend hai tumhari jo help kare", None, None),
    ("msg me when you reach", None, None),
    ("koi ladki nahi samjhegi", None, None),
    ("Anybody wants to buy telegram acc\nOr\nAnyone wants to buy c!!p r;;p direct video", "promo", automod.STRONG),
    ("anybody wants to buy telegram acc", "promo", automod.STRONG),
    ("rp server join karo", None, None),
    ("kids ka video dekho cute", None, None),
    ("wow!amazing yaar", None, None),
    ("VC me aajao sab", None, None),
    ("Kisi ke pass gc he toh add karo", None, None),
    ("mafia join karo sab", None, None),
    ("rap video ka link do", None, None),
    # abuse / swearing
    ("teri maa ki chut", "abuse", automod.STRONG),
    ("madarchod", "abuse", automod.STRONG),
    ("Apni maa ki chut se vibrator hta lio", "abuse", automod.STRONG),
    ("bc kya kar raha hai", None, None),
    ("chutiya hai kya lode", None, None),
    ("pussy", "badwords", automod.STRONG),
    ("send pusssy pics", "badwords", automod.STRONG),
    ("isko rape kar dunga", "badwords", automod.STRONG),
    ("you slut", "badwords", automod.STRONG),
    ("rapper badshah ka gaana grape juice therapist", None, None),
    ("what the fuck yaar", None, None),
    ("bohot grand party thi, bakchodi mat kar", None, None),
    # commands are never classified
    ("/ban spam", None, None),
]

LINKS = [
    ("join t.me/+AbCdEf123", 1),
    ("t.me/SomeChannel aao", 1),
    ("chat.whatsapp.com/Abc123 join", 1),
    ("t.me/addstickers/cats", 0),
    ("t.me/MyGroup", 0),  # own chat
    ("https://example.com", 0),
]


def main():
    bad = 0
    for text, cat, strength in CASES:
        hits = [h for h in automod.classify(text) if cat is None or h.category == cat]
        if cat is None:
            # Innocent text: nothing may match (Hindi maa-behen gaali is off by default, so ignore it).
            wrong = [h for h in hits if h.category != "abuse"]
            ok = not wrong
            got = wrong
        else:
            ok = bool(hits) and hits[0].strength == strength
            got = hits
        if not ok:
            bad += 1
            print(f"FAIL {text!r}: expected {cat}/{strength}, got {got}")
    for text, n in LINKS:
        got = automod.invite_links(text, "mygroup")
        if len(got) != n:
            bad += 1
            print(f"FAIL link {text!r}: expected {n}, got {got}")
    for name, expect in [("HotGirlsNSFW", True), ("desi_bhabhi_pack", True), ("Cute Cats", False),
                         ("Essex FC", False), ("sex stickers", True), ("Sexy Boy Memes", False),
                         ("Fucking Memes", False), ("go to horny jail", False), ("horny girls", True)]:
        if automod.nsfw_pack_name(name) != expect:
            bad += 1
            print(f"FAIL pack {name!r}")
    total = len(CASES) + len(LINKS) + 9
    print(f"{total - bad}/{total} passed")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
