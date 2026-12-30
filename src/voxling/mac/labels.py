"""The Mac window's words in the interface language.

Most come from the shared catalogues of ``ui.i18n``. The ones only this window says are here, with their translations:
write them with ``own`` and show them, or anything else that may be English, with ``shown``.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ..core import text as sentences
from ..core.text import Message
from ..ui import i18n
from ..ui.i18n import tr

# Interface language -> the name the providers' instructions use for it.
LANGUAGES = {"en": "English", "ar": "Arabic", "fr": "French", "es": "Spanish", "nl": "Dutch"}

# Commands to try. ``actions.match_action`` must know them, so they are not left to a translator.
EXAMPLES = {
    "en": ("Open Notes", "Open Downloads", "Open Calculator"),
    "ar": ("افتح الملاحظات", "افتح التنزيلات", "افتح الحاسبة"),
    "fr": ("Ouvre Notes", "Ouvre Téléchargements", "Ouvre Calculette"),
    "es": ("Abre Notas", "Abre Descargas", "Abre Calculadora"),
    "nl": ("Open Notities", "Open Downloads", "Open Rekenmachine"),
}

_ORDER = ("ar", "es", "fr", "nl")
# English -> Arabic, Spanish, French, Dutch.
_OWN = {
    "Send": ("إرسال", "Enviar", "Envoyer", "Versturen"),
    "You": ("أنت", "Tú", "Vous", "Jij"),
    "Task": ("المهمة", "Tarea", "Tâche", "Taak"),
    "Picture": ("صورة", "Imagen", "Image", "Afbeelding"),
    "Clear conversation": ("مسح المحادثة", "Borrar conversación", "Effacer la conversation", "Gesprek wissen"),
    "Try again": ("حاول مرة أخرى", "Intentar de nuevo", "Réessayer", "Opnieuw proberen"),
    "Open System Settings": ("فتح إعدادات النظام", "Abrir Ajustes del Sistema", "Ouvrir Réglages Système",
                             "Systeeminstellingen openen"),
    "Check the key": ("تحقق من المفتاح", "Revisar la clave", "Vérifier la clé", "Sleutel controleren"),
    "Add a key": ("إضافة مفتاح", "Añadir una clave", "Ajouter une clé", "Sleutel toevoegen"),
    "Ask out loud, or type below, in your own words. Voxling opens apps and folders at once, and asks for your Yes before "
    "anything else on your Mac.": (
        "اسأل بصوتك أو اكتب في الأسفل بكلماتك. يفتح فوكسلينغ التطبيقات والمجلدات فورًا، ويطلب موافقتك قبل أي شيء آخر على جهازك.",
        "Pregunta en voz alta o escribe abajo, con tus palabras. Voxling abre apps y carpetas al momento, y te pide un sí antes "
        "de cualquier otra cosa en tu Mac.",
        "Parlez ou écrivez ci-dessous, avec vos mots. Voxling ouvre tout de suite les apps et les dossiers, et demande votre "
        "accord avant toute autre action sur votre Mac.",
        "Vraag het hardop of typ hieronder, in je eigen woorden. Voxling opent apps en mappen meteen en vraagt om je ja voordat "
        "het iets anders op je Mac doet."),
    "Ask a question, or say what to do": (
        "اطرح سؤالًا أو قل ما تريد فعله", "Haz una pregunta o di qué hacer", "Posez une question ou dites quoi faire",
        "Stel een vraag of zeg wat er moet gebeuren"),
    "Add a key to talk and ask questions. Commands such as “{example}” work without one.": (
        "أضف مفتاحًا لتتحدث وتطرح الأسئلة. تعمل الأوامر مثل «{example}» من دون مفتاح.",
        "Añade una clave para hablar y hacer preguntas. Los comandos como «{example}» funcionan sin ella.",
        "Ajoutez une clé pour parler et poser des questions. Les commandes comme « {example} » fonctionnent sans clé.",
        "Voeg een sleutel toe om te praten en vragen te stellen. Opdrachten zoals ‘{example}’ werken ook zonder."),
    "Voxling asks for your Yes before it does this.": (
        "يطلب فوكسلينغ موافقتك قبل تنفيذ هذا.", "Voxling te pide un sí antes de hacerlo.",
        "Voxling demande votre accord avant de le faire.", "Voxling vraagt om je ja voordat het dit doet."),
    "Nothing happens until you click Yes.": (
        "لن يحدث شيء حتى تنقر على «نعم».", "No pasa nada hasta que haces clic en Sí.",
        "Rien ne se passe avant que vous cliquiez sur Oui.", "Er gebeurt niets totdat je op Ja klikt."),
    "Say “yes” or press the button. The conversation goes on.": (
        "قل «نعم» أو اضغط على الزر. تستمر المحادثة.", "Di «sí» o pulsa el botón. La conversación continúa.",
        "Dites « oui » ou appuyez sur le bouton. La conversation continue.",
        "Zeg ‘ja’ of druk op de knop. Het gesprek gaat door."),
    "Voxling remembers this conversation until you clear it.": (
        "يتذكر فوكسلينغ هذه المحادثة حتى تمسحها.", "Voxling recuerda esta conversación hasta que la borres.",
        "Voxling garde cette conversation en mémoire jusqu’à ce que vous l’effaciez.",
        "Voxling onthoudt dit gesprek totdat je het wist."),
    "Do these {n} steps?": (
        "هل تريد تنفيذ هذه الخطوات ({n})؟", "¿Hacer estos {n} pasos?", "Exécuter ces {n} étapes ?", "Deze {n} stappen uitvoeren?"),
    "This app may start working as soon as it opens.": (
        "قد يبدأ هذا التطبيق العمل بمجرد فتحه.", "Esta app puede empezar a actuar en cuanto se abra.",
        "Cette app peut se mettre à agir dès son ouverture.", "Deze app kan meteen iets gaan doen als hij opent."),
    "Voxling has no email address for these people: {names}. Add them in Settings > Your people, or give the addresses.": (
        "لا يملك Voxling عنوان بريد لهؤلاء الأشخاص: {names}. أضفهم في الإعدادات > أشخاصك، أو اذكر العناوين.",
        "Voxling no tiene la dirección de correo de estas personas: {names}. Añádelas en Ajustes > Tus personas, o da las direcciones.",
        "Voxling n’a pas l’adresse e-mail de ces personnes : {names}. Ajoutez-les dans Réglages > Vos personnes, ou donnez les adresses.",
        "Voxling heeft geen e-mailadres van deze personen: {names}. Voeg ze toe in Instellingen > Je personen, of geef de adressen."),
    # a video on YouTube
    "Search YouTube for “{query}” and open the newest video in Safari?": (
        "هل تريد البحث في YouTube عن «{query}» وفتح أحدث فيديو في Safari؟",
        "¿Buscar «{query}» en YouTube y abrir el vídeo más reciente en Safari?",
        "Chercher « {query} » sur YouTube et ouvrir la vidéo la plus récente dans Safari ?",
        "Op YouTube zoeken naar ‘{query}’ en de nieuwste video in Safari openen?"),
    "Search YouTube for “{query}” and open the best match in Safari?": (
        "هل تريد البحث في YouTube عن «{query}» وفتح أنسب فيديو في Safari؟",
        "¿Buscar «{query}» en YouTube y abrir el vídeo que mejor encaje en Safari?",
        "Chercher « {query} » sur YouTube et ouvrir la vidéo la plus pertinente dans Safari ?",
        "Op YouTube zoeken naar ‘{query}’ en de best passende video in Safari openen?"),
    "The newest video YouTube lists for “{query}” is {video}. Open it in Safari?": (
        "أحدث فيديو يعرضه YouTube عن «{query}» هو {video}. هل تريد فتحه في Safari؟",
        "El vídeo más reciente que muestra YouTube sobre «{query}» es {video}. ¿Abrirlo en Safari?",
        "La vidéo la plus récente que YouTube propose pour « {query} » est {video}. L’ouvrir dans Safari ?",
        "De nieuwste video die YouTube toont voor ‘{query}’ is {video}. Openen in Safari?"),
    "Open {video} on YouTube in Safari?": (
        "هل تريد فتح {video} على YouTube في Safari؟", "¿Abrir {video} de YouTube en Safari?",
        "Ouvrir {video} sur YouTube dans Safari ?", "{video} op YouTube openen in Safari?"),
    "YouTube gave no dates, so there may be a newer one.": (
        "لم يعرض YouTube أي تواريخ، فقد يوجد فيديو أحدث.", "YouTube no dio fechas, así que puede haber uno más reciente.",
        "YouTube n’a pas donné de dates : il peut y en avoir une plus récente.",
        "YouTube gaf geen datums, dus er kan een nieuwere zijn."),
    "YouTube lists no video for “{query}”. Nothing was opened.": (
        "لا يعرض YouTube أي فيديو عن «{query}». لم يُفتح شيء.", "YouTube no muestra ningún vídeo sobre «{query}». No se abrió nada.",
        "YouTube ne propose aucune vidéo pour « {query} ». Rien n’a été ouvert.",
        "YouTube toont geen video voor ‘{query}’. Er is niets geopend."),
    "Voxling could not read YouTube’s results, so nothing was opened.": (
        "تعذّر على فوكسلينغ قراءة نتائج YouTube، فلم يُفتح شيء.", "Voxling no pudo leer los resultados de YouTube, así que no abrió nada.",
        "Voxling n’a pas pu lire les résultats de YouTube, donc rien n’a été ouvert.",
        "Voxling kon de resultaten van YouTube niet lezen, dus er is niets geopend."),
    "Opened {video} on YouTube.": (
        "تم فتح {video} على YouTube.", "Se abrió {video} en YouTube.", "{video} est ouverte sur YouTube.", "{video} is geopend op YouTube."),
    "Voxling cannot see what it did. Look at the app.": (
        "لا يستطيع فوكسلينغ رؤية ما حدث. انظر إلى التطبيق.", "Voxling no puede ver el resultado. Mira la app.",
        "Voxling ne peut pas voir le résultat. Regardez l’app.", "Voxling kan niet zien wat er gebeurde. Kijk in de app."),
    "Read this web page, send its text to {service} for a summary and save it as a new Word file?": (
        "هل تريد قراءة هذه الصفحة وإرسال نصها إلى {service} لتلخيصه وحفظه في ملف Word جديد؟",
        "¿Leer esta página web, enviar su texto a {service} para resumirlo y guardarlo en un archivo de Word nuevo?",
        "Lire cette page web, envoyer son texte à {service} pour un résumé et l’enregistrer dans un nouveau fichier Word ?",
        "Deze webpagina lezen, de tekst naar {service} sturen voor een samenvatting en die in een nieuw Word-bestand bewaren?"),
    "Read these web pages, send their text to {service} for summaries and save each one as a new Word file?": (
        "هل تريد قراءة هذه الصفحات وإرسال نصوصها إلى {service} لتلخيصها وحفظ كل واحدة في ملف Word جديد؟",
        "¿Leer estas páginas web, enviar su texto a {service} para resumirlo y guardar cada una en un archivo de Word nuevo?",
        "Lire ces pages web, envoyer leur texte à {service} pour des résumés et enregistrer chacune dans un nouveau fichier Word ?",
        "Deze webpagina’s lezen, de tekst naar {service} sturen voor samenvattingen en elk in een nieuw Word-bestand bewaren?"),
    "Read these web pages, send their text to {service} for summaries and save them in one new Word file?": (
        "هل تريد قراءة هذه الصفحات وإرسال نصوصها إلى {service} لتلخيصها وحفظها في ملف Word جديد واحد؟",
        "¿Leer estas páginas web, enviar su texto a {service} para resumirlo y guardarlo todo en un archivo de Word nuevo?",
        "Lire ces pages web, envoyer leur texte à {service} pour des résumés et les enregistrer dans un seul nouveau fichier Word ?",
        "Deze webpagina’s lezen, de tekst naar {service} sturen voor samenvattingen en alles in één nieuw Word-bestand bewaren?"),
    "You choose the folder next.": (
        "تختار المجلد بعد ذلك.", "Después eliges la carpeta.", "Vous choisissez ensuite le dossier.", "Daarna kies je de map."),
    "Would run at once: {title}.": (
        "سيُنفَّذ فورًا: {title}.", "Se haría al momento: {title}.", "Serait fait tout de suite : {title}.",
        "Zou meteen gebeuren: {title}."),
    # the log
    "If something goes wrong, the log says what Voxling did. It never holds your keys or what you say or type.": (
        "إذا حدث خطأ، يوضح السجل ما فعله فوكسلينغ. لا يحتوي أبدًا على مفاتيحك ولا على ما تقوله أو تكتبه.",
        "Si algo falla, el registro dice qué hizo Voxling. Nunca contiene tus claves ni lo que dices o escribes.",
        "En cas de problème, le journal indique ce que Voxling a fait. Il ne contient jamais vos clés ni ce que vous dites ou écrivez.",
        "Als er iets misgaat, staat in het logboek wat Voxling deed. Je sleutels en wat je zegt of typt staan er nooit in."),
    "Show log in Finder": ("إظهار السجل في Finder", "Mostrar el registro en el Finder", "Afficher le journal dans le Finder",
                           "Logboek tonen in Finder"),
    "Copy diagnostics": ("نسخ بيانات التشخيص", "Copiar diagnóstico", "Copier le diagnostic", "Diagnose kopiëren"),
    "There is no log yet.": ("لا يوجد سجل بعد.", "Todavía no hay registro.", "Il n’y a pas encore de journal.",
                             "Er is nog geen logboek."),
    "Copied. It holds versions, permissions and the last problems, and nothing you said or typed.": (
        "تم النسخ. يحتوي على الإصدارات والأذونات وآخر المشكلات، ولا شيء مما قلته أو كتبته.",
        "Copiado. Contiene versiones, permisos y los últimos problemas, y nada de lo que dijiste o escribiste.",
        "Copié. Il contient les versions, les autorisations et les derniers problèmes, et rien de ce que vous avez dit ou écrit.",
        "Gekopieerd. Het bevat versies, toestemmingen en de laatste problemen, en niets van wat je zei of typte."),
    # what went wrong, and why it matters
    "Voxling needs the microphone to hear you. Switch it on for Voxling there, then try again.": (
        "يحتاج فوكسلينغ إلى الميكروفون ليسمعك. فعّله لفوكسلينغ هناك، ثم حاول مرة أخرى.",
        "Voxling necesita el micrófono para oírte. Actívalo allí para Voxling e inténtalo de nuevo.",
        "Voxling a besoin du microphone pour vous entendre. Activez-le pour Voxling à cet endroit, puis réessayez.",
        "Voxling heeft de microfoon nodig om je te horen. Zet die daar aan voor Voxling en probeer het opnieuw."),
    "Voxling needs this to see the display or window you choose to share. macOS applies it only after you quit Voxling "
    "and open it again.": (
        "يحتاج فوكسلينغ إلى هذا الإذن ليرى الشاشة أو النافذة التي تختار مشاركتها. لا يطبّقه macOS إلا بعد إنهاء فوكسلينغ وفتحه من جديد.",
        "Voxling lo necesita para ver la pantalla o la ventana que decidas compartir. macOS lo aplica solo después de salir de "
        "Voxling y volver a abrirlo.",
        "Voxling en a besoin pour voir l’écran ou la fenêtre que vous choisissez de partager. macOS ne l’applique qu’après "
        "avoir quitté et rouvert Voxling.",
        "Voxling heeft dit nodig om het scherm of venster te zien dat je wilt delen. macOS past het pas toe nadat je Voxling "
        "hebt gestopt en opnieuw geopend."),
    "Keys are kept in macOS Keychain. If macOS asks whether Voxling may use it, choose Allow.": (
        "تُحفظ المفاتيح في سلسلة مفاتيح macOS. إذا سألك macOS هل تسمح لفوكسلينغ باستخدامها، فاختر «السماح».",
        "Las claves se guardan en el llavero de macOS. Si macOS pregunta si Voxling puede usarlo, elige Permitir.",
        "Les clés sont conservées dans le trousseau de macOS. Si macOS demande si Voxling peut l’utiliser, choisissez Autoriser.",
        "Sleutels staan in de sleutelhanger van macOS. Kies ‘Sta toe’ als macOS vraagt of Voxling die mag gebruiken."),
    "Voice and answers need a key. Commands such as “{example}” work without one.": (
        "يحتاج الصوت والإجابات إلى مفتاح. تعمل الأوامر مثل «{example}» من دون مفتاح.",
        "La voz y las respuestas necesitan una clave. Los comandos como «{example}» funcionan sin ella.",
        "La voix et les réponses nécessitent une clé. Les commandes comme « {example} » fonctionnent sans clé.",
        "Voor spraak en antwoorden is een sleutel nodig. Opdrachten zoals ‘{example}’ werken ook zonder."),
    "Nothing was sent. Your words seem to hold a key, a password or a card number. Take it out and send again.": (
        "لم يُرسل شيء. يبدو أن كلامك يحتوي على مفتاح أو كلمة مرور أو رقم بطاقة. احذفه ثم أرسل مرة أخرى.",
        "No se envió nada. Parece que tu texto contiene una clave, una contraseña o un número de tarjeta. Quítalo y vuelve a enviar.",
        "Rien n’a été envoyé. Votre texte semble contenir une clé, un mot de passe ou un numéro de carte. Retirez-le et renvoyez.",
        "Er is niets verstuurd. Je tekst lijkt een sleutel, wachtwoord of kaartnummer te bevatten. Haal het weg en verstuur opnieuw."),
    "Nothing was sent. You can change the limit in Settings.": (
        "لم يُرسل شيء. يمكنك تغيير الحد في الإعدادات.", "No se envió nada. Puedes cambiar el límite en Ajustes.",
        "Rien n’a été envoyé. Vous pouvez modifier la limite dans Paramètres.",
        "Er is niets verstuurd. Je kunt de limiet wijzigen in Instellingen."),
    "Open the window you want to show, then try again.": (
        "افتح النافذة التي تريد عرضها، ثم حاول مرة أخرى.", "Abre la ventana que quieres mostrar e inténtalo de nuevo.",
        "Ouvrez la fenêtre que vous voulez montrer, puis réessayez.", "Open het venster dat je wilt laten zien en probeer het opnieuw."),
    "Check the spelling, or bring the window with that text to the front.": (
        "تحقق من الإملاء، أو انقل النافذة التي فيها هذا النص إلى المقدمة.",
        "Revisa la ortografía o pon delante la ventana que tiene ese texto.",
        "Vérifiez l’orthographe ou mettez au premier plan la fenêtre qui contient ce texte.",
        "Controleer de spelling of haal het venster met die tekst naar voren."),
    "Your question is below again. Share the display or attach the picture once more, then send it.": (
        "سؤالك مكتوب في الأسفل من جديد. شارك الشاشة أو أرفق الصورة مرة أخرى، ثم أرسله.",
        "Tu pregunta vuelve a estar abajo. Comparte la pantalla o adjunta la imagen otra vez y envíala.",
        "Votre question est de nouveau ci-dessous. Partagez l’écran ou joignez l’image encore une fois, puis envoyez-la.",
        "Je vraag staat weer hieronder. Deel het scherm of voeg de afbeelding opnieuw toe en verstuur hem."),
    # the first time
    "Voxling listens, answers and does small jobs on your Mac. First, choose how it gets its answers.": (
        "يستمع فوكسلينغ إليك ويجيبك وينجز مهام صغيرة على جهازك. اختر أولًا من أين يأتي بالإجابات.",
        "Voxling escucha, responde y hace pequeñas tareas en tu Mac. Primero elige de dónde saca las respuestas.",
        "Voxling écoute, répond et effectue de petites tâches sur votre Mac. Choisissez d’abord d’où viennent ses réponses.",
        "Voxling luistert, antwoordt en doet kleine klussen op je Mac. Kies eerst waar de antwoorden vandaan komen."),
    "I have a Voxling key": ("لدي مفتاح فوكسلينغ", "Tengo una clave de Voxling", "J’ai une clé Voxling", "Ik heb een Voxling-sleutel"),
    "It is in the email you got when you subscribed. One key for everything.": (
        "تجده في الرسالة التي وصلتك عند الاشتراك. مفتاح واحد لكل شيء.",
        "Está en el correo que recibiste al suscribirte. Una sola clave para todo.",
        "Elle se trouve dans l’e-mail reçu lors de votre abonnement. Une seule clé pour tout.",
        "Die staat in de e-mail die je kreeg toen je je abonneerde. Eén sleutel voor alles."),
    "I have my own AI key": ("لدي مفتاح ذكاء اصطناعي خاص بي", "Tengo mi propia clave de IA", "J’ai ma propre clé d’IA",
                             "Ik heb mijn eigen AI-sleutel"),
    "From Google or OpenAI. Google also gives free ones.": (
        "من Google أو OpenAI. تقدّم Google مفاتيح مجانية أيضًا.", "De Google u OpenAI. Google también las da gratis.",
        "De Google ou d’OpenAI. Google en propose aussi des gratuites.", "Van Google of OpenAI. Google geeft ook gratis sleutels."),
    "Without a key, commands such as “{example}” still work. You can add one later with the API key button.": (
        "تعمل الأوامر مثل «{example}» من دون مفتاح أيضًا. يمكنك إضافة مفتاح لاحقًا من زر «مفتاح API».",
        "Sin clave, los comandos como «{example}» también funcionan. Puedes añadir una más tarde con el botón Clave API.",
        "Sans clé, les commandes comme « {example} » fonctionnent quand même. Vous pourrez en ajouter une plus tard avec le bouton Clé API.",
        "Zonder sleutel werken opdrachten zoals ‘{example}’ ook. Je kunt er later een toevoegen met de knop API-sleutel."),
    "Paste your Voxling key": ("الصق مفتاح فوكسلينغ", "Pega tu clave de Voxling", "Collez votre clé Voxling", "Plak je Voxling-sleutel"),
    "Copy the whole key from your Voxling email. Voxling checks it, then keeps it in macOS Keychain.": (
        "انسخ المفتاح كاملًا من رسالة فوكسلينغ. يتحقق منه فوكسلينغ ثم يحفظه في سلسلة مفاتيح macOS.",
        "Copia la clave completa del correo de Voxling. Voxling la comprueba y la guarda en el llavero de macOS.",
        "Copiez la clé entière depuis l’e-mail de Voxling. Voxling la vérifie, puis la conserve dans le trousseau de macOS.",
        "Kopieer de hele sleutel uit de e-mail van Voxling. Voxling controleert hem en bewaart hem in de sleutelhanger van macOS."),
    "Paste your AI key": ("الصق مفتاح الذكاء الاصطناعي", "Pega tu clave de IA", "Collez votre clé d’IA", "Plak je AI-sleutel"),
    "Choose who made your key. Voxling checks it, then keeps it in macOS Keychain.": (
        "اختر الجهة التي أصدرت مفتاحك. يتحقق منه فوكسلينغ ثم يحفظه في سلسلة مفاتيح macOS.",
        "Elige de quién es tu clave. Voxling la comprueba y la guarda en el llavero de macOS.",
        "Choisissez d’où vient votre clé. Voxling la vérifie, puis la conserve dans le trousseau de macOS.",
        "Kies van wie je sleutel is. Voxling controleert hem en bewaart hem in de sleutelhanger van macOS."),
    "Save without checking": ("حفظ من دون تحقق", "Guardar sin comprobar", "Enregistrer sans vérifier", "Opslaan zonder controle"),
    "Wait a minute and try again, or turn on billing for the key where you made it.": (
        "انتظر دقيقة ثم حاول مرة أخرى، أو فعّل الفوترة للمفتاح في المكان الذي أنشأته فيه.",
        "Espera un minuto e inténtalo de nuevo, o activa la facturación de la clave donde la creaste.",
        "Attendez une minute et réessayez, ou activez la facturation de la clé là où vous l’avez créée.",
        "Wacht een minuut en probeer het opnieuw, of zet betaling voor de sleutel aan waar je hem hebt gemaakt."),
    "Choose the other service, or go back and use a Voxling key.": (
        "اختر الخدمة الأخرى، أو ارجع واستخدم مفتاح فوكسلينغ.", "Elige el otro servicio o vuelve atrás y usa una clave de Voxling.",
        "Choisissez l’autre service, ou revenez en arrière et utilisez une clé Voxling.",
        "Kies de andere dienst, of ga terug en gebruik een Voxling-sleutel."),
    "Try again in a moment, or save it without checking.": (
        "حاول مرة أخرى بعد قليل، أو احفظه من دون تحقق.", "Inténtalo de nuevo en un momento o guárdala sin comprobar.",
        "Réessayez dans un instant, ou enregistrez-la sans vérifier.", "Probeer het zo opnieuw, of sla hem op zonder controle."),
    "Let Voxling hear and see": ("اسمح لفوكسلينغ بأن يسمع ويرى", "Deja que Voxling oiga y vea",
                                 "Laissez Voxling entendre et voir", "Laat Voxling horen en zien"),
    "macOS asks you about each of these. Allow the ones you want; the rest can wait until you need them.": (
        "يسألك macOS عن كل إذن منها. اسمح بما تريده الآن، ويمكن تأجيل الباقي إلى حين تحتاج إليه.",
        "macOS te pregunta por cada uno. Permite los que quieras; los demás pueden esperar hasta que los necesites.",
        "macOS vous interroge sur chacune de ces autorisations. Accordez celles que vous voulez ; les autres peuvent attendre.",
        "macOS vraagt je naar elk hiervan. Sta toe wat je wilt; de rest kan wachten tot je het nodig hebt."),
    "Microphone": ("الميكروفون", "Micrófono", "Microphone", "Microfoon"),
    "To hear you, only after you start a conversation.": (
        "ليسمعك، فقط بعد أن تبدأ محادثة.", "Para oírte, solo después de que inicies una conversación.",
        "Pour vous entendre, seulement après que vous avez lancé une conversation.", "Om je te horen, alleen nadat je een gesprek start."),
    "Screen Recording": ("تسجيل الشاشة", "Grabación de pantalla", "Enregistrement de l’écran", "Schermopname"),
    "To see your display or one window, only when you choose to share it.": (
        "ليرى شاشتك أو نافذة واحدة، فقط عندما تختار مشاركتها.",
        "Para ver tu pantalla o una ventana, solo cuando decidas compartirla.",
        "Pour voir votre écran ou une fenêtre, seulement quand vous choisissez de les partager.",
        "Om je scherm of één venster te zien, alleen als je het zelf deelt."),
    "Accessibility": ("تسهيلات الاستخدام", "Accesibilidad", "Accessibilité", "Toegankelijkheid"),
    "To cover password fields before a picture is taken, and to click a button after your Yes.": (
        "ليغطي حقول كلمات المرور قبل التقاط أي صورة، ولينقر على زر بعد موافقتك.",
        "Para tapar los campos de contraseña antes de tomar una imagen y para hacer clic en un botón tras tu sí.",
        "Pour masquer les champs de mot de passe avant toute capture, et pour cliquer sur un bouton après votre accord.",
        "Om wachtwoordvelden af te dekken voordat er een opname wordt gemaakt, en om na je ja op een knop te klikken."),
    "macOS turns on Screen Recording only after you quit Voxling and open it again. What you set up here is kept.": (
        "لا يفعّل macOS تسجيل الشاشة إلا بعد إنهاء فوكسلينغ وفتحه من جديد. سيبقى كل ما أعددته هنا محفوظًا.",
        "macOS activa la grabación de pantalla solo después de salir de Voxling y volver a abrirlo. Lo que configures aquí se conserva.",
        "macOS n’active l’enregistrement de l’écran qu’après avoir quitté et rouvert Voxling. Vos choix sont conservés.",
        "macOS zet schermopname pas aan nadat je Voxling hebt gestopt en opnieuw geopend. Wat je hier instelt blijft bewaard."),
}
OWN: dict[str, dict[str, str]] = {
    english: dict(zip(_ORDER, said, strict=True)) for english, said in _OWN.items()}

_make = sentences.fmt  # under its own name the shared catalogues would be asked to hold these sentences too


def own(english: str, **values: Any) -> str:
    """A sentence of this window. It stays English until ``shown``, like every ``core.text.Message``."""
    if english not in OWN:
        raise KeyError(english)
    return _make(english, **values) if values else english


def _one(text: str) -> str | None:
    """The translation of one sentence, or None when there is none."""
    whole = sentences.recall(text)
    template = whole.template if whole is not None and whole.sep is None else str(text)
    if template in OWN:
        said = OWN[template].get(i18n.current(), template)
        values = whole.values if whole is not None else {}
        return said.format(**{k: shown(v) if isinstance(v, Message) else v for k, v in values.items()}) if values else said
    said = tr(text)
    return said if said != text else None


def shown(text: str) -> str:
    """``text`` in the window's language. Sentences that were put side by side somewhere as plain text (an error and
    its hint) are looked up one by one, so that half of a message does not stay English."""
    if not text or i18n.current() == i18n.SOURCE:
        return str(text)
    whole = sentences.recall(text)
    if whole is not None and whole.sep is not None:
        return whole.sep.join(shown(part) for part in whole.values.values())
    said = _one(text)
    if said is not None:
        return said
    if "\n" in text:
        return "\n".join(shown(line) for line in str(text).split("\n"))
    bare = str(text).rstrip(".…")
    if bare and bare != text and (said := _one(bare)) is not None:
        return said + str(text)[len(bare):]
    parts, done = re.split(r"(?<=[.!?])\s+", str(text)), []
    while len(parts) > 1 or done and parts:
        for end in range(len(parts), 0, -1):  # the longest known run first: some entries are two sentences
            said = _one(" ".join(parts[:end]))
            if said is not None or end == 1:
                done.append(said if said is not None else parts[0])
                parts = parts[end:]
                break
    return " ".join(done) if done else str(text)


class Words:
    """Texts that stay on the screen: said once here, and again in the new language when it changes."""

    def __init__(self) -> None:
        self._said: list[tuple[Callable[[str], object], str]] = []

    def put(self, setter: Callable[[str], object], text: str) -> None:
        self._said.append((setter, text))
        setter(shown(text))

    def refresh(self) -> None:
        for setter, text in self._said:
            setter(shown(text))
