"""Main window labels. Keep internal mode IDs independent of the display language."""
from __future__ import annotations

LANGUAGES = ("English", "Arabic", "French", "Spanish", "Dutch")

_LABELS = {
    "Safari to Word": ("من سفاري إلى وورد", "Safari vers Word", "Safari a Word", "Safari naar Word"),
    "Paste open HTTPS addresses separated by spaces": (
        "ألصق عناوين HTTPS المفتوحة وافصل بينها بمسافات", "Collez les adresses HTTPS séparées par des espaces",
        "Pega direcciones HTTPS separadas por espacios", "Plak HTTPS-adressen met spaties ertussen"),
    "Reads matching Safari tabs locally. No AI request.": (
        "تُقرأ صفحات سفاري المطابقة محلياً دون إرسالها إلى الذكاء الاصطناعي.",
        "Lecture locale des onglets Safari correspondants, sans IA.",
        "Lectura local de pestañas de Safari coincidentes, sin IA.",
        "Leest overeenkomende Safari-tabbladen lokaal, zonder AI."),
    "Local apps": ("تطبيقات محلية", "Apps locales", "Apps locales", "Lokale apps"),
    "App commands only. No AI requests or screen sharing.": (
        "أوامر التطبيقات فقط. لا تُرسل طلبات للذكاء الاصطناعي ولا تُشارك الشاشة.",
        "Commandes locales uniquement, sans IA ni partage d’écran.",
        "Solo comandos locales, sin IA ni pantalla compartida.",
        "Alleen lokale opdrachten, zonder AI of schermdeling."),
    "What would you like to do?": ("كيف أقدر أساعدك؟", "Que souhaitez-vous faire ?", "¿Qué quieres hacer?", "Wat wil je doen?"),
    "Choose a local command below and review it before it runs.": (
        "اختر أمرًا محليًا من الأسفل وراجعه قبل التنفيذ.",
        "Choisissez une commande locale, puis vérifiez-la avant de continuer.",
        "Elige un comando local y revísalo antes de ejecutarlo.",
        "Kies hieronder een lokale opdracht en controleer deze voor je verdergaat."),
    "Add an API key for voice or text help. To show one app, choose One window and review the snapshot first.": (
        "أضف مفتاح API للمساعدة بالصوت أو الكتابة. لمشاركة تطبيق واحد، اختر «نافذة واحدة» وراجع اللقطة قبل إرسالها.",
        "Ajoutez une clé API pour obtenir de l’aide vocale ou écrite. Sélectionnez « Une fenêtre » pour vérifier sa capture avant de l’envoyer.",
        "Añade una clave API para recibir ayuda por voz o texto. Elige «Una ventana» para revisar la captura antes de enviarla.",
        "Voeg een API-sleutel toe voor spraak of tekst. Kies ‘Eén venster’ om de opname te bekijken voor je deze verstuurt."),
    "Offline rehearsal. No actions, provider requests or history.": (
        "تجربة محلية بلا تنفيذ أو إرسال أو حفظ للسجل.", "Simulation locale, sans exécution ni historique.",
        "Práctica local sin ejecutar acciones ni guardar historial.", "Lokaal oefenen zonder acties of geschiedenis."),
    "Local Accessibility and text recognition. No clicks.": (
        "البحث محلي عبر تسهيلات الاستخدام والتعرف على النصوص، بدون نقر.",
        "Recherche locale et reconnaissance de texte sans clic.",
        "Búsqueda y reconocimiento de texto locales, sin hacer clic.",
        "Lokaal zoeken en tekst herkennen zonder te klikken."),
    "Requires Accessibility. Only verified controls can be clicked.": (
        "يحتاج إلى تسهيلات الاستخدام. لا يُنقر إلا على الأزرار التي تم التحقق منها.",
        "Nécessite Accessibilité. Seules les cibles vérifiées sont cliquables.",
        "Requiere Accesibilidad. Solo se puede hacer clic en controles verificados.",
        "Vereist Toegankelijkheid. Alleen gecontroleerde knoppen zijn klikbaar."),
    "{p} generates one image. API charges may apply.": (
        "ينشئ {p} صورة واحدة. قد تُطبّق رسوم.", "{p} crée une image. Des frais sont possibles.",
        "{p} genera una imagen. Se pueden aplicar cargos.", "{p} maakt één afbeelding. Er kunnen kosten zijn."),
    "Assistant": ("المساعد", "Assistant", "Asistente", "Assistent"),
    "Practice": ("تجربة", "Simulation", "Práctica", "Oefenen"),
    "Find on screen": ("ابحث على الشاشة", "Trouver à l’écran", "Buscar en pantalla", "Zoek op scherm"),
    "Control": ("تحكم", "Contrôle", "Control", "Bediening"),
    "Create image": ("إنشاء صورة", "Créer une image", "Crear imagen", "Afbeelding maken"),
    "Apps": ("التطبيقات", "Apps", "Apps", "Apps"),
    "API key": ("مفتاح API", "Clé API", "Clave API", "API-sleutel"),
    "Settings": ("الإعدادات", "Réglages", "Ajustes", "Instellingen"),
    "Start voice": ("ابدأ المحادثة", "Parler", "Hablar", "Praten"),
    "Stop": ("إيقاف", "Arrêter", "Detener", "Stoppen"),
    "Share main display": ("مشاركة الشاشة الرئيسية", "Partager l’écran", "Compartir pantalla", "Deel hoofdscherm"),
    "One window": ("نافذة واحدة", "Une fenêtre", "Una ventana", "Eén venster"),
    "Camera": ("الكاميرا", "Caméra", "Cámara", "Camera"),
    "Attach photo": ("إرفاق صورة", "Joindre une photo", "Adjuntar foto", "Foto toevoegen"),
    "Remove image": ("إزالة الصورة", "Retirer l’image", "Quitar imagen", "Foto verwijderen"),
    "Save PNG": ("حفظ PNG", "Enregistrer PNG", "Guardar PNG", "PNG opslaan"),
    "Ready": ("جاهز", "Prêt", "Listo", "Klaar"),
    "Review": ("مراجعة", "Vérifier", "Revisar", "Controleren"),
    "Preview": ("معاينة", "Aperçu", "Vista previa", "Voorbeeld"),
    "Find": ("بحث", "Trouver", "Buscar", "Zoeken"),
    "Ask": ("اسأل", "Demander à", "Preguntar a", "Vraag"),
    "Open Notes": ("افتح الملاحظات", "Ouvre Notes", "Abre Notas", "Open Notities"),
    "Open Downloads": ("افتح التنزيلات", "Ouvre Téléchargements", "Abre Descargas", "Open Downloads"),
    "افتح الحاسبة": ("افتح الحاسبة", "Ouvre Calculette", "Abre Calculadora", "Open Rekenmachine"),
    "Type a question or local command": ("اكتب سؤالاً أو أمراً محلياً", "Question ou commande locale",
                                         "Pregunta o comando local", "Vraag of lokale opdracht"),
    "Type an app command": ("اكتب أمراً للتطبيق", "Commande d’application", "Comando de la app", "Appopdracht"),
    "Text to locate": ("النص المطلوب", "Texte à trouver", "Texto que buscar", "Te zoeken tekst"),
    "Button label or navigation command": ("اسم الزر أو أمر التنقل", "Bouton ou commande de navigation",
                                           "Botón o comando de navegación", "Knopnaam of navigatieopdracht"),
    "Describe an image": ("صف الصورة", "Décrivez une image", "Describe una imagen", "Beschrijf een afbeelding"),
    "Typed questions go to {p}. Voice uses {p}. API charges may apply.": (
        "تُرسل الأسئلة المكتوبة إلى {p} والصوت إلى {p}. قد تُطبّق رسوم.",
        "Texte vers {p}, voix vers {p}. Des frais peuvent s’appliquer.",
        "Texto a {p} y voz a {p}. Se pueden aplicar cargos.",
        "Tekst gaat naar {p}, spraak naar {p}. Er kunnen kosten zijn."),
    "This typed command stays on your Mac. No photo or screen is sent.": (
        "يبقى هذا الأمر على جهازك. لن تُرسل أي صورة أو لقطة شاشة.",
        "Commande locale. Aucune image ni capture envoyée.",
        "Comando local. No se envían fotos ni capturas.",
        "Lokale opdracht. Er wordt geen foto of scherm gedeeld."),
    "One screenshot goes to {p} with text. Voice shares repeated frames with {p}.": (
        "تُرسل لقطة واحدة مع النص إلى {p}. تُرسل لقطات متكررة إلى {p} أثناء المحادثة الصوتية.",
        "Une capture avec le texte vers {p}. En vocal, captures répétées vers {p}.",
        "Una captura con el texto a {p}. En voz, capturas repetidas a {p}.",
        "Eén schermafbeelding met tekst naar {p}. Bij spraak gaan er meerdere naar {p}."),
    "One image will go to {p} with your typed question.": (
        "ستُرسل صورة واحدة مع سؤالك المكتوب إلى {p}.", "Une image sera jointe à votre question pour {p}.",
        "Se enviará una imagen con tu pregunta a {p}.", "Eén afbeelding gaat met je vraag naar {p}."),
    " Your preferences will be included once with text.": (
        " ستُرفق تفضيلاتك مرة واحدة مع النص.", " Préférences incluses une fois avec le texte.",
        " Se incluyen tus preferencias una vez con el texto.", " Je voorkeuren gaan eenmalig mee met de tekst."),
}


def translated(text, language):
    if language == "English" or text not in _LABELS or language not in LANGUAGES:
        return text
    return _LABELS[text][LANGUAGES.index(language) - 1]
