"""Conservative French ASR review and idiom hints for Hy-MT."""
from collections import deque
from difflib import SequenceMatcher
import re
from threading import Lock
import unicodedata

# Match an expression inside a full sentence. Only a glossary hint is passed to MT.
IDIOMS = [
    (r"têtes? de turc", "tête de Turc", "受气包"),
    (r"fermiers?", "fermier", "农夫"),
    (r"cir\w+ (?:les|mes|tes|ses|nos|vos|leurs) bottes", "cirer les bottes", "擦亮靴子"),
    (r"chat dans la gorge", "avoir un chat dans la gorge", "嗓子发哑"),
    (r"(?:pas|plus) (?:de |tes |vos |ses |mes |nos )?oignons", "c'est pas tes oignons", "不关你的事"),
    (r"pos\w* un lapin", "poser un lapin", "放鸽子"),
    (r"pleu\w* des cordes", "il pleut des cordes", "下着倾盆大雨"),
    (r"donne\w* (?:ma|ta|sa|notre|votre) langue au chat", "donner sa langue au chat", "猜不出来，认输了"),
    (r"(?:tomb\w*|tombe) dans les pommes", "tomber dans les pommes", "晕倒"),
    (r"cass\w* les pieds", "casser les pieds", "烦人"),
    (r"coût\w* les yeux de la tête", "coûter les yeux de la tête", "贵得离谱"),
    (r"avoir le cafard|(?:ai|as|a|ont|avait) le cafard", "avoir le cafard", "心情低落"),
    (r"^laisse tomber[.!?]*$", "laisse tomber", "算了"),
    (r"ras.le.bol", "en avoir ras-le-bol", "受够了"),
    (r"(?:failli|risqué d[e’']) y passer", "faillir y passer", "差点丧命"),
    (r"(?:ne |n’|n')?(?:vaut|valait) pas le coup", "ne pas valoir le coup", "不值得"),
    (r"(?:se |me |te |nous |vous )fou\w* de (?:ma|ta|sa|notre|votre) gueule", "se foutre de ma gueule", "耍我"),
]


def glossary(text):
    return [(fr, zh) for pattern, fr, zh in IDIOMS if re.search(r"\b(?:"+pattern+r")\b",text,re.I)][:3]


def normalize_idiom(text):
    # Restrict the near-homophone to possessive/target constructions. A prop
    # called 'une tête de truc' can be literal and must not be changed globally.
    return re.sub(r"(?i)\b((?:notre|votre|leur|ma|ta|sa|comme|pour)\s+(?:nouvelle\s+)?)tête de truc\b",
                  r"\1tête de Turc", text)


def key(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def sound_key(text):
    folded = unicodedata.normalize("NFKD", text.lower()).encode("ascii","ignore").decode()
    words = re.findall("[a-z0-9]+",folded)
    sounds = []
    for word in words:
        w = re.sub("eaux?|aux?", "o", word)
        w = re.sub("ph", "f", w)
        w = re.sub("qu|c(?![eyi])", "k", w)
        w = re.sub(r"(.)\1+",r"\1",w)
        w = re.sub(r"(?:ent|es|[tsdx])$", "", w) if len(w)>3 else w
        sounds.append(w)
    return "".join(sounds)


def plausible(raw, candidate, alternative=""):
    """Keep a single local, sound-alike change. Protect numbers and negation."""
    if not candidate or len(candidate)>len(raw)+14 or key(candidate)==key(raw):
        return False
    if re.search(r"[\u4e00-\u9fff<>|{}\n]",candidate):
        return False
    protect = r"\b(?:pas|jamais|plus|aucun|rien|sans|non|oui|personne|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|\d+)\b"
    if re.findall(protect,key(raw))!=re.findall(protect,key(candidate)):
        return False
    a,b = key(raw).split(),key(candidate).split()
    changes = [(i,j,k,l) for tag,i,j,k,l in SequenceMatcher(None,a,b).get_opcodes() if tag!="equal"]
    if not changes or len(changes)>2:
        return False
    supported = key(candidate)==key(alternative) and bool(alternative)
    if sum(max(j-i,l-k) for i,j,k,l in changes) > (4 if supported else 3):
        return False
    for i,j,k,l in changes:
        old,new = sound_key(" ".join(a[i:j])),sound_key(" ".join(b[k:l]))
        if not old or not new or SequenceMatcher(None,old,new).ratio() < (.47 if supported else .74):
            return False
    return True


class Dialogue:
    """Timestamped history isolated to one session. Silence breaks scene continuity."""
    def __init__(self):
        self.items = deque(maxlen=6)
        self.lock = Lock()

    def before(self, start):
        with self.lock:
            if self.items and start-self.items[-1][0] > 8:
                self.items.clear()
            return tuple(fr for end,fr in self.items if start-end < 35)

    def remember(self, end, fr):
        with self.lock:
            self.items.append((end,fr))

    def revise(self, end, fr):
        with self.lock:
            for i,(stamp,_) in enumerate(self.items):
                if stamp==end:
                    self.items[i]=(end,fr)
                    break


SYSTEM = """Tu corriges une transcription automatique de film français. Utilise les répliques précédentes et, si disponible, une seconde écoute pour corriger les confusions phonétiques, les expressions figées et l'orthographe du dernier segment. Respecte le sens, les noms propres, la négation et le registre oral. Ne complète pas les fragments. Si tu hésites, recopie le segment initial. Réponds uniquement par le segment en français, sans commentaire."""


def review(pipeline, raw, alternative, context, story=""):
    def safe(text):
        return text.replace("<|","").replace("|>","").replace("\n"," ")
    history = "\n".join(safe(x) for x in context[-6:])[-520:]
    alt = safe(alternative) if alternative and key(raw)!=key(alternative) else ""
    scene = f"Scène :\n{history}\nSeconde écoute : {alt}\nSegment initial : {safe(raw)}"
    if story:
        scene = ("Contexte de l'œuvre (uniquement pour l'orthographe des noms et des termes ; "
                 "ne le recopie pas et ne complète aucun fragment) :\n" + safe(story)[:1600] +
                 "\n\n" + scene)
    limit = min(85,18+len(raw)//2)
    if callable(getattr(pipeline, "complete", None)):
        answer = pipeline.complete([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": scene},
        ], max_tokens=limit)
    else:
        prompt = (f"<|im_start|>system\n{SYSTEM}<|im_end|>\n<|im_start|>user\n"
                  f"{scene}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        answer = pipeline.generate(prompt, max_new_tokens=limit,
                                   do_sample=False, repetition_penalty=1.,
                                   apply_chat_template=False, stop_strings={"\n"})
    answer = str(answer).strip()
    if "</think>" in answer:
        answer = answer.rsplit("</think>", 1)[-1].strip()
    candidate = (answer.splitlines()[0] if answer else "").strip().strip('«»" ').lstrip("= ")
    candidate = normalize_idiom(candidate)
    if key(candidate) in {key(line) for line in context}:
        return raw
    return candidate if plausible(raw,candidate,alt) else raw
