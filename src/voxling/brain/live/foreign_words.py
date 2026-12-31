"""Is a sentence in Latin letters in none of the languages it may be in? (``keep_language``)

On 31 Dec 2026 an English speaker got a short sentence in Vietnamese. It is written mostly in ASCII letters, so it did
not count as another script, and only a few languages are told by their words, so nothing named it either.

The evidence is counted over the words that begin with a small letter, so a name ("Nguyễn Thị Ánh", "Łukasz Żak") says
nothing, and always over several of them:

- words that belong to another language and not to one the sentence may be in (``_ELSEWHERE``);
- words with letters that none of the languages told by their words uses ("dịch", "tłumaczę"; not "crème");
- against them, the everyday words of its own languages (``_EVERYDAY``).

That a sentence has no everyday word says nothing by itself: "Partly cloudy, eighteen degrees, light winds" has none.

Only text helpers live here. The lists are short on purpose: in doubt a sentence is heard.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

FEW = 4  # fewer words than this never tell a language
BEGINS = 5  # the voice waits for this many words while none of them is known

_EVERYDAY = {
    "en": """a about above across actually add added after again against all almost already also although always am an and
        another any anyone anything app apps are aren't around as ask at available away back be because been before being
        below best better between both but button by call called can can't cannot change changes check click close come could
        couldn't create current currently day did didn't different do document does doesn't doing don't done down draft each
        easy either email emails end enough even event every everyone everything far few file files find first five folder
        for found four from full get gets getting give go goes going gone good got great had has hasn't have haven't he help
        her here he's hers him his hold how however i i'd i'll i'm i've if in into is isn't it it'd it'll it's its itself
        just keep kind know last later least left less let let's like likely list little long look looking looks lot made
        mail main make makes making many may maybe me mean means meeting message might minute moment more morning most
        much must my name need needs never new next nice no none not nothing now of off often ok okay old on once one ones
        only open opening or other others our out over own page part people perhaps please possible put quick quickly
        quite rather read ready really right said same save saved say saying says second see seems send sent set several
        she should show shows side since so some someone something soon sorry start started still stop such sure take
        takes tell text than thank thanks that that's the their them then there there's these they they'll they're
        they've thing things think this those three through time title to today together tomorrow too top try trying two
        under until up us use used using very want wants was wasn't way we we'll we're we've week welcome well went were
        weren't what what's when where whether which while who why will window with within without won't word words work
        working works would wouldn't write writing written yes yesterday yet you you'd you'll you're you've your
        yours""",
    "es": """a abierto abre abrir acá además ahí ahora al algo alguien algún alguna algunas algunos allí antes aplicación
        aquel aquí archivo archivos así aún aunque ayer ayuda bajo bien buen buena bueno busca buscar cada casi cerca claro
        como cómo con correo correos cosa cosas creo crear cual cuál cualquier cuando cuándo cuanto cuánto cuatro cuenta da
        dado de debe deben decir del dentro desde después día días dice diga dijo dime donde dónde dos durante e él el ella
        ellas ellos embargo en encima enseguida entonces entre era eran eres es esa favor esas escribir ese eso esos esta está
        estaba están estar estás estas este esto estos estoy fácil fecha fue fuera ha haber había hace hacer hacia haga han
        has hasta hay haya he hecho hizo hola hora horas hoy igual incluso ir la las le les línea listo lista llama lo los
        luego lugar mañana mas más me mejor menos mensaje mi mí mientras minutos mis misma mismo momento mostrar mucho
        mucha muchas muchos muy nada nadie necesita necesito ni ningún ninguna no nombre nos nosotros nueva nuevo nunca o
        otra otras otro otros página palabras para parece parte pero persona personas poco podemos poder podría por porque
        primer primera primero pronto pues pueda puede pueden puedes puedo qué que quién quien quiere quieres quiero quizás
        reunión sabe se sea según segundo segundos seguro ser será si sí sido siempre siguiente sin sino sitio sobre sola
        solo sólo son soy su sus tal también tampoco tan tanto te tendrá tenemos tener tengo texto tiempo tiene tienen tienes
        toda todas todavía todo todos tres tu tú tus última último un una unas uno unos usa usar usted ustedes va vamos van
        varias varios vas veces ventana ver vez voy y ya yo""",
    "fr": """à afin ai ailleurs ainsi alors appli application après as assez attendez au aucun aucune aujourd'hui aussi autre
        autres aux avait avant avec avez avoir avons beaucoup besoin bien bon bonjour bonne bouton c ça car ce ceci cela
        celle celui ces cet cette ceux chaque chez choisir chose choses cinq comme comment contre d d'abord d'accord d'autres
        d'un d'une dans de début déjà demain depuis dernier dernière derrière des désolé deux devant devez dire dit document
        doit doivent donc dont du elle elles en encore enfin ensuite entre envoyer es est et étaient était été être eu eux
        exemple facile faire fais fait faites faut fenêtre fichier fichiers fin fois font gens hier heure heures ici il ils
        instant j j'ai je jour jours jusqu'à juste l l'autre là la laquelle le lequel les leur leurs ligne lire liste lorsque
        lui m ma mais maintenant mal me mes message mieux mis moins mon même mêmes mettre minute minutes moi moment mot mots n
        n'a n'est ne ni nom non nos notre nous nouveau nouvelle nouvelles on ont ou où oui ouvert ouvre ouvrir page par parce
        parfait partie pas pendant personne personnes petit petite peu peut peut-être peuvent peux place plus plusieurs pour
        pourquoi pourrait pouvez premier première prendre près presque prêt puis puisque qu qu'elle qu'il qu'ils qu'on quand
        quatre que quel quelle quelles quelqu'un quelque quelques quels qui quoi réunion rien s s'il sa sans se seconde
        secondes selon sera ses seulement si soit sommes son sont sous souvent suis suite sur t ta tard tel telle temps tes
        texte titre toi ton tôt toujours tous tout toute toutes très trois trop trouve trouver tu un une va vais vers veut
        veux voici voilà voir vont vos votre voulez vous vrai vraiment y""",
    "nl": """aan aangemaakt achter af al alle alleen alles als altijd ander andere anders app bedankt begin beide ben bent
        beter bij bijna binnen boven buiten daar daarna dag dagen dan dank dat de denk derde deze die dingen dit doe doen
        doet door dus e-mail e-mails een één eens eerst eerste eigen elk elke en er erg even gaan ga gaat gebruik gebruiken
        gedaan geef geen geeft gelijk genoeg geopend geval gewoon goed goede graag haar had hallo hebben hebt heeft heel hem
        hen het hetzelfde heb hier hij hoe hoeveel hun iemand iets ik in is ja jaar je jij jou jouw jullie kan keer kijk kijken
        klaar klein klik knop kom komen komt kon kun kunnen kunt laat laatste laten lang later lees lezen links lijkt lijst
        maak maakt maar maken man meer meest meestal men mensen met mij mijn minder minuten misschien moet moeten mogelijk
        moment morgen mouw na naam naar nadat nee neem net niemand niet niets nieuw nieuwe nog nodig nooit nu of om omdat
        onder ons onze ook op open openen openstaan opslaan over paar pagina per precies recht regel samen sinds snel soms
        staan staat steeds stuk stuur te tegen tekst terug terwijl tijd tijdens titel toch toe toen tot tussen twee u uit uur
        uw vaak van vanaf vandaag veel venster ver verder vergadering vier vijf vind vinden volgende volgens voor voordat
        vraag waar waarom wacht want waren was wat we week weer weet wel welke werk werken werkt weten wie wij wil willen
        wilt woorden word worden wordt zal ze zeer zeg zegt zelf zetten zich zie zien ziet zij zijn zo zoals zoek zoeken
        zonder zou zullen""",
}

# Everyday words of languages Voxling has no other word list for. One that is also a word of a language the sentence may
# be in says nothing (``strange``).
_ELSEWHERE = {
    "vi": """anh bạn bây bằng các cái cho chỉ chúng chưa chờ có của cùng dịch để đã đang đây đến đi điều đó được em gì
        giờ hãy không khi là làm lại lên mình một mở này năm ngay người nhé như những nói nội ở rồi sẽ sang sau sự ta tại
        thì tiếng tin tìm tôi trong trên từ và vào vâng về với vui xem xin xong ạ gửi thư lịch việc giúp""",
    "tr": """acaba adet al ama ancak artık aynı az bana bazı ben beni benim bir biraz birkaç bitti biz bu bugün bunu bunun
        burada buyurun çok çünkü da daha de değil diye e-postayı e-postanın en evet gibi göre hangi hazır hemen hepsi her
        için içinde ile ilgili iki ise istiyorsanız işte kadar kaydettim kez ki mi mı mu mü nasıl ne o olan olarak oldu
        olduğunu olur onu oluşturuyorum sana sen seni siz size sizin sonra şimdi şu tamam tamamlandı tarafından tüm üzere
        üzerinde elbette saat toplantı toplantıyı kaydediyorum kaydedildi var ve veya ya yapıyorum yarın yeni yok yoksa çeviriyorum açıyorum lütfen metni dosyayı""",
    "pl": """a aby albo ale bardzo będzie bo być był była było by chcesz co coś czy dla do dobrze dzisiaj gdy gdzie go i ich
        ile im inne ja jak jako je jego jej jest jestem jeszcze jeśli już każdy kiedy które który która lub ma mam masz mi
        może możesz można na nad nie nic niż o od oraz po pod ponieważ proszę przed przez przy są się tak także tam te tego
        ten teraz to treść tu twoje twój tylko tym w wiadomość wiadomości wszystko więc z za zaraz ze że żeby spotkanie
        jasne oczywiście otwieram tłumaczę zapisałem plik język""",
    "id": """ada adalah akan aku anda apa atau bagaimana bahasa baik baru bisa boleh buka dalam dan dapat dari dengan di
        dia hanya harus ini isi itu jadi jika juga kalau kami kamu karena ke kepada kita lagi lalu lebih mari masih mau
        membuat membuka menerjemahkan mereka menyimpan oleh pada paling perlu pesan rapat saat saja sama sampai sangat saya
        sebagai sebentar sebuah secara sedang segera sekarang semua seperti setelah silakan sudah surel tahu telah tentang
        teks tersebut tetapi tidak tolong tunggu untuk yang ya tentu""",
    "pt": """agora ainda ali amanhã ao aos apenas aqui aquele arquivo as até bom com como corpo da das de dela dele depois do dos e
        ela ele eles em enquanto então era essa esse esta está estão estou eu faço fazer foi favor fui hoje isso isto já lhe mais mas
        mensagem mesmo meu minha muito na não nas nem no nos nossa nosso numa o obrigado onde os ou para pela pelo pode
        por posso porque pouco pronto quando que quem reunião são se seja sem será seu seus só sou sua suas também te tem
        tempo tenho texto toda todos traduzindo tudo um uma vai você vocês vou abrindo criando certo""",
    "it": """adesso ai al alla apro alle allora anche ancora aperto avere bene c'è che chi ci ciò come con cosa così da dal dalla
        dei del della delle dello di dopo dove due e è ed era essere fa fare fatto gli già grazie ha hai hanno ho i il in io
        l'ho la le lei lo loro lui ma messaggio mi mia mio molto ne nel nella nelle nessun no noi non nostro o ogni ora per
        perché però più po' poi posso prima proprio può puoi qualcosa quale quando quello questa queste questi questo qui
        quindi riunione sarà se sei senza si sì solo sono sta stai sto su sua subito sul sulla suo testo ti traducendo tra
        tu tua tuo certo tutti tutto un un'altra una uno va vuoi aprendo""",
    "de": """aber alle als also am an auch auf aus bei beim bin bis bist bitte da damit dann das dass dein deine dem den der
        des die dies diese diesen dieser dir dich doch durch ein eine einem einen einer erst es etwas fertig für ganz gar
        gerade gibt gleich gut habe haben hat hier ich ihm ihn ihnen ihr ihre im in ist jetzt kann kannst kein keine können
        mache machen man mehr mein meine mich mir mit nach nicht nichts noch nun nur ob oder ohne schon sehr sein seine seit
        sich sie sind so sobald soll über um und uns unter vom von vor war was weil wenn wer werde werden wie wir wird wurde
        zu zum zur zwei einen gerne klar natürlich öffne übersetze""",
    "sv": """alla att av blir bara båda de dem den det detta din ditt du efter eller en ett finns från få för gör ha han har
        henne här hon hur i inte jag jobbar kan klar klart kommer lite med men mig min mycket mötet nu när nästa någon och
        också om oss på redan sedan ska skriver som till två under upp ut var vad vi vill är åt öppnar okej självklart över översätter""",
    "ro": """acest această acum al ale am ar are au bine ca care ce cea cel cu cum da dacă dar de deci deschid din după e
        este eu fi fost în încă la le mai mesajul mult ne nu o pe pentru poate prin sau se sunt să și textul toate traduc
        un unde va vă voi""",
    "cs": """a aby ale až bude být by byl co dnes do hned i já jak jako je jeho jen jestli ještě jsem jsou již kde když
        která které který ma má máte mi může na nebo není od po pod pro protože při s se si ta tak také tam teď ten text to
        toho tu už v ve však vám z za že překládám otevírám zprávu""",
}

# Letters beyond a to z that the languages told by their words use: each borrows words from the others ("crème brûlée").
_LETTERS = {"es": "áéíóúüñ", "fr": "àâæçéèêëîïôœùûüÿ", "nl": "áàéèêëíïóöúü"}
_LOANS = frozenset("smörgåsbord ångström são".split())

_ANYWHERE = frozenset("app apps email emails e-mail e-mails mail pdf ok okay online internet chat video web".split())  # said in all

_EVERYDAY_WORDS = {code: frozenset(words.split()) for code, words in _EVERYDAY.items()}
_ELSEWHERE_WORDS = {code: frozenset(words.split()) for code, words in _ELSEWHERE.items()}
_ALPHABET = frozenset("abcdefghijklmnopqrstuvwxyz'-" + "".join(_LETTERS.values()))
_WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
_STARTS = re.compile(r"(?:^|[.!?\u2026:]\s+|\n)[\"'¿¡(]*$")


def tells(code: str) -> bool:
    """There is a word list to hold a sentence in this language against."""
    return code in _EVERYDAY_WORDS


def _parts(word: str) -> list[str]:
    """The pieces a word is looked up by: whole, then each side of its apostrophe or hyphen ("l'agenda", "dis-moi")."""
    return [word, *(p for p in re.split(r"['-]", word) if p)]


def everyday(text: str, code: str) -> int:
    """How many words of ``text`` are everyday words of this language."""
    words = _EVERYDAY_WORDS.get(code) or _ELSEWHERE_WORDS.get(code) or frozenset()
    flat = unicodedata.normalize("NFC", str(text or "")).replace("\u2019", "'").casefold()
    return sum(any(p in words for p in _parts(m.group())) for m in _WORD.finditer(flat))


def at_least(text: str, code: str) -> bool:
    """As many words of ``text`` are everyday words of this language as of any other: nothing speaks against it."""
    own = everyday(text, code)
    return own > 0 and own >= max(everyday(text, c) for c in {*_EVERYDAY_WORDS, *_ELSEWHERE_WORDS} - {code})


def unnamed(text: str) -> str:
    """The language of ``_ELSEWHERE`` that Voxling can't name otherwise and that this line shows, "" for none: more of its
    words are that language's than any other's ("Como está o tempo em Lisboa hoje?" is not Spanish)."""
    best, code = max((everyday(text, c), c) for c in _ELSEWHERE_WORDS if c != "de")
    return code if best >= 3 and best > max(everyday(text, c) for c in (*_EVERYDAY_WORDS, "de")) else ""


class Evidence:
    """What the words of a text say about its language, held against the languages ``codes`` it may be in."""

    def __init__(self, text: str, codes: Iterable[str]) -> None:
        own = [c for c in codes if c in _EVERYDAY_WORDS]
        everyday = frozenset().union(*(_EVERYDAY_WORDS[c] for c in own))
        flat = unicodedata.normalize("NFC", str(text or "")).replace("\u2019", "'")
        self.words = self.known = self.marked = 0
        self.first_strange = False  # it begins with a word of another language ("Baik, ...")
        hits = dict.fromkeys(_ELSEWHERE_WORDS, 0)
        for m in _WORD.finditer(flat):
            word, low = m.group(), m.group().casefold()
            if low in _ANYWHERE:
                continue
            known = any(p in everyday for p in _parts(low))
            elsewhere = [] if known else [c for c, words in _ELSEWHERE_WORDS.items() if low in words]
            if not word[0].islower():
                begins = bool(_STARTS.search(flat[:m.start()]))
                if not begins or not (known or elsewhere):
                    continue  # a name, or it may be one
                self.first_strange |= bool(elsewhere) and not self.words
            self.words += 1
            self.known += known
            if not known:
                self.marked += low not in _LOANS and any(ch not in _ALPHABET for ch in low)
                for c in elsewhere:
                    hits[c] += 1
        self.hits = max(hits.values(), default=0)

    @property
    def strange(self) -> bool:
        """The text is in none of its languages."""
        n, known = self.words, self.known
        if n < FEW:
            return False
        return (self.hits >= 3 and self.hits >= known and known * 2 <= n and self.hits * 3 >= n
                or self.marked >= 3 and self.marked * 3 >= n and known * 4 <= n
                or self.marked >= 2 and self.hits >= 1 and self.marked * 3 >= n and known * 4 <= n)

    @property
    def at_home(self) -> bool:
        """At least two in three words, and three of them, are everyday words of its languages."""
        return self.known >= 3 and self.known * 3 >= self.words * 2

    @property
    def leaning(self) -> bool:
        """The first words look like another language, or like none, but are too few to tell: more of them decide."""
        n, known = self.words, self.known
        if self.strange:
            return True
        if not n:
            return False
        odd = max(self.hits, self.marked)
        return bool(odd and odd >= known and known * 2 <= n) or (not known and 2 <= n < BEGINS)
