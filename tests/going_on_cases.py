"""Lines that go on with the same piece of work, and lines that ask for something of their own (``asked.goes_on``), in the
five languages. (the line, what was asked before, the state of that work, what Voxling said just before)."""

NEWS = ("go to Reuters News and then take the top six news articles, open each one in a separate tab, and then summarize "
        "each one of them and put each summary in a new Word document")
GMAIL = "Okay, I want you to create an event on my Gmail calendar."
BLOCKED = "Reuters wants to check that you are human. Please do the check in the open tab, then say continue."
WHERE = "Where should I save the documents?"
OPEN, DONE, NEW, RUNNING = "open", "done", "new", "running"

SAME = [
    # they say it: continue, try again, I did what was in the way
    ("I verified the access. Continue with your job.", NEWS, OPEN, BLOCKED),
    ("continue", NEWS, OPEN, ""),
    ("Continue please", NEWS, OPEN, BLOCKED),
    ("Okay, go on.", NEWS, OPEN, BLOCKED),
    ("Go ahead", NEWS, OPEN, BLOCKED),
    ("go on with your work", NEWS, OPEN, ""),
    ("Try again", NEWS, OPEN, "I couldn't open Reuters."),
    ("Can you try it again now?", NEWS, OPEN, ""),
    ("Retry.", NEWS, OPEN, ""),
    ("Why don't you try again?", NEWS, OPEN, ""),
    ("I did it", NEWS, OPEN, BLOCKED),
    ("I passed the check", NEWS, OPEN, BLOCKED),
    ("Okay, I have passed the verification, so you can keep going with the articles.", NEWS, OPEN, BLOCKED),
    ("I signed in.", NEWS, OPEN, "Please sign in first."),
    ("I'm logged in now", NEWS, OPEN, ""),
    ("It works now", NEWS, OPEN, ""),
    ("the page is open now", NEWS, OPEN, ""),
    ("The check is done.", NEWS, OPEN, ""),
    ("Done.", NEWS, OPEN, BLOCKED),
    ("You should be able to access it now.", NEWS, OPEN, BLOCKED),
    ("I accepted the cookies, carry on and be quick", NEWS, OPEN, BLOCKED),
    ("Stop. No wait, continue.", NEWS, OPEN, ""),
    ("Continue, but put them in Documents", NEWS, OPEN, ""),
    ("Continue and also send them to Ahmed by email", NEWS, OPEN, ""),
    ("I clicked the button, please finish the rest", NEWS, OPEN, ""),
    ("do the rest of the articles", NEWS, OPEN, ""),
    ("Ya lo hice, continúa.", NEWS, OPEN, BLOCKED),
    ("Ya pasé la verificación, sigue con tu trabajo", NEWS, OPEN, BLOCKED),
    ("Inténtalo de nuevo", NEWS, OPEN, ""),
    ("ya inicié sesión", NEWS, OPEN, ""),
    ("Ahora funciona", NEWS, OPEN, ""),
    ("vuelve a intentarlo por favor", NEWS, OPEN, ""),
    ("C'est fait, continue.", NEWS, OPEN, BLOCKED),
    ("J'ai passé la vérification, tu peux continuer", NEWS, OPEN, BLOCKED),
    ("Réessaie", NEWS, OPEN, ""),
    ("ça marche maintenant", NEWS, OPEN, ""),
    ("je me suis connecté", NEWS, OPEN, ""),
    ("reprends ton travail", NEWS, OPEN, ""),
    ("Ik heb het gedaan, ga door.", NEWS, OPEN, BLOCKED),
    ("Probeer het opnieuw", NEWS, OPEN, ""),
    ("Ik ben ingelogd, ga verder met je werk", NEWS, OPEN, ""),
    ("het werkt nu", NEWS, OPEN, ""),
    ("خلصت، كمل", NEWS, OPEN, BLOCKED),
    ("تحققت من الدخول، كمل شغلك", NEWS, OPEN, BLOCKED),
    ("جرب مرة ثانية", NEWS, OPEN, ""),
    ("حاول مرة أخرى لو سمحت", NEWS, OPEN, ""),
    ("سجلت الدخول", NEWS, OPEN, ""),
    ("الموقع بيشتغل الآن", NEWS, OPEN, ""),
    ("ممكن تكمل؟", NEWS, OPEN, ""),
    ("تابع العمل", NEWS, OPEN, ""),
    ("I verified it, كمل", NEWS, OPEN, BLOCKED),
    # answers, changes, more of it
    ("On the desktop.", NEWS, OPEN, WHERE),
    ("Yes", NEWS, OPEN, "Should I try again?"),
    ("in Arabic", NEWS, OPEN, ""),
    ("the second one", NEWS, OPEN, "Which one would you like?"),
    ("make it five", NEWS, OPEN, ""),
    ("Save them in Documents instead", NEWS, OPEN, ""),
    ("Skip the second one", NEWS, OPEN, ""),
    ("Use the BBC instead", NEWS, OPEN, ""),
    ("and put them on the desktop", NEWS, RUNNING, ""),
    ("One page is enough", "Create a Word document about cats on my desktop", NEW, "How long should it be?"),
    # the whole request again
    ("I want you to create on Gmail calendar. The same event for next Friday the 25th at 7:00 p.m. and name it dummy event.",
     GMAIL, RUNNING, ""),
    ("Friday at 7 pm, and name it dummy event", GMAIL, OPEN, "What are the title, the date and the time?"),
    ("Open the top six articles from Reuters again, each in its own tab, and a Word document for each summary", NEWS, OPEN, ""),
    ("The top six articles from Reuters, each summary in a Word document", NEWS, OPEN, "Reuters could not be opened."),
    # finished work: only when they say so
    ("Do it again", NEWS, DONE, ""),
    ("continue", NEWS, DONE, ""),
    ("Do the same for the BBC", NEWS, DONE, ""),
    ("haz lo mismo con El País", NEWS, DONE, ""),
    ("fais la même chose avec Le Monde", NEWS, DONE, ""),
    ("doe hetzelfde voor NOS", NEWS, DONE, ""),
    ("نفس الشي من الجزيرة", NEWS, DONE, ""),
    ("Yes, please", "Create a Word document about cats on my desktop", DONE, "Shall I save it as well?"),
]

OTHER = [
    ("Write a letter to the bank", NEWS, OPEN, BLOCKED),
    ("Now write a Word letter to my bank about the fees", NEWS, OPEN, ""),
    ("No, write a letter to the bank in Word", NEWS, OPEN, "Should I try again?"),
    ("Continue. Now write a letter to the bank", NEWS, OPEN, ""),
    ("Never mind", NEWS, OPEN, BLOCKED),
    ("forget it, open YouTube", NEWS, OPEN, BLOCKED),
    ("Don't continue", NEWS, OPEN, ""),
    ("Stop", NEWS, OPEN, ""),
    ("Try again later", NEWS, OPEN, ""),
    ("Go on YouTube and play some music", NEWS, OPEN, ""),
    ("go to the BBC website and open the weather", NEWS, OPEN, ""),
    ("Go ahead and turn up the volume", NEWS, OPEN, ""),
    ("Open Excel and make a budget", NEWS, OPEN, ""),
    ("Now summarize this article into a Word document", NEWS, OPEN, ""),
    ("translate this page to Arabic", NEWS, OPEN, ""),
    ("What's the weather today?", NEWS, OPEN, ""),
    ("Why did it fail?", NEWS, OPEN, BLOCKED),
    ("did you continue?", NEWS, OPEN, ""),
    ("Create an event on Monday at 3 called dentist", "Create an event tomorrow at 5 called gym", OPEN, ""),
    ("Create a PowerPoint about space", "Create a Word document about cats on my desktop", OPEN, ""),
    ("Create a Word document about dogs", "Create a Word document about cats on my desktop", OPEN, ""),
    ("Send an email to Sam about the meeting", NEWS, OPEN, ""),
    ("Escribe una carta al banco", NEWS, OPEN, ""),
    ("Olvídalo", NEWS, OPEN, ""),
    ("no sigas", NEWS, OPEN, ""),
    ("Abre YouTube otra vez", NEWS, OPEN, ""),
    ("Écris une lettre à la banque", NEWS, OPEN, ""),
    ("ne continue pas", NEWS, OPEN, ""),
    ("laisse tomber", NEWS, OPEN, ""),
    ("Schrijf een brief aan de bank", NEWS, OPEN, ""),
    ("laat maar", NEWS, OPEN, ""),
    ("ga niet door", NEWS, OPEN, ""),
    ("اكتب رسالة للبنك", NEWS, OPEN, ""),
    ("لا تكمل", NEWS, OPEN, ""),
    ("افتح يوتيوب", NEWS, OPEN, ""),
    ("كيف حالك؟", NEWS, OPEN, ""),
    # finished work
    ("Create a Word document about dogs", NEWS, DONE, ""),
    ("On the desktop.", NEWS, DONE, ""),
    ("I did it", NEWS, DONE, ""),
    ("And write a letter to the bank", NEWS, DONE, ""),
    ("make them longer", NEWS, DONE, ""),
    ("Thank you", NEWS, DONE, ""),
]

# Said in other words than the rule was made with, and what comes right after "continue".
SAME += [(text, NEWS + " On the desktop.", OPEN, "Reuters could not be opened.") for text in (
    "Alright, I solved the captcha, please carry on", "ok it's open now, go ahead and finish it", "I accepted the cookies",
    "I'm logged in now, can you try once more?", "Done. Keep going", "Please continue what you were doing",
    "Now it should work, retry", "I clicked I'm not a robot, continue", "ya pasé la verificación, sigue",
    "listo, ya acepté las cookies, inténtalo otra vez", "j'ai passé la vérification, continue ton travail",
    "c'est bon, tu peux reprendre", "ik ben ingelogd, probeer het opnieuw", "het is gelukt, ga maar verder",
    "عملت التحقق، كمل شغلك", "سجلت الدخول، حاول كمان مرة", "yalla كمل", "ok continúa please", "Continue the documents",
    "Continue with the summaries please", "Continue the news thing", "continue with the word files",
    "It sent me an email with a code, I entered it, continue", "Continue the job you started earlier",
    "Continue the documents, the site works now", "continue with the rest of the articles", "Continúa con los resúmenes",
    "continue avec les articles", "ga door met de samenvattingen", "كمل الملخصات", "كمل الشغل",
    "The site sent me a message, it works now", "go on with Reuters", "continue with the second one",
    "continue the access is fine now", "continue the human check is done", "Continue from where you stopped",
    "continue what I asked you", "continue as I told you", "please continue with that", "continue la tarea",
    "continue le travail", "ga verder met het werk", "ga verder waar je gebleven was", "sigue con lo que estabas haciendo",
    "continue where you left off", "continue the same way", "continue on the desktop",
    "Continue with your job please the site is open")]
OTHER += [(text, NEWS + " On the desktop.", OPEN, "Reuters could not be opened.") for text in (
    "Open my downloads folder", "What's on my calendar today?", "Create a document about the history of Jordan",
    "Send an email to Sam saying I'm late", "Continue the letter to the bank I started yesterday",
    "Search for flights to Paris", "Can you make a presentation about whales?", "Abre YouTube", "Quelle heure est-il ?",
    "Maak een lijst met boodschappen in Excel", "افتح اليوتيوب", "كم الساعة؟", "I signed in to Gmail, send Sam an email",
    "stop", "Read this page to me", "Make a Word document with my shopping list and save it",
    "Continue with the letter to the bank", "Continue my presentation about whales", "Continúa con la carta al banco",
    "continue la lettre à la banque", "ga door met de brief aan de bank", "كمل الرسالة للبنك",
    "Continue the budget in Excel", "continue the email to Sam", "keep going with the presentation",
    "continue the essay about whales", "Continue my homework", "continue el informe para Sam", "continue mon rapport",
    "ga verder met mijn verslag")]

# The rest of a sentence that speech to text cut in two (23 Dec 2026): (the first half, the second one). The user paused before
# where it goes, and what they named there, a document, was not in the first half.
HALVES = [
    ("I want you to open Yahoo News and take the top six news articles. Put summary for each one of them.", (
        "in a word document on my desktop.", "In a Word document on my desktop", "in Word documents on my desktop",
        "into a separate Word document", "on my desktop in a Word document", "as Word documents", "each in a Word document")),
    ("افتح ياهو نيوز وخذ أهم ست أخبار وحط ملخص لكل واحد منهم.", ("في ملف وورد على سطح المكتب", "على سطح المكتب في ملف وورد",
                                                               "بملف وورد على سطح المكتب")),
    ("Abre Yahoo Noticias, toma las seis noticias principales y pon un resumen de cada una de ellas.", (
        "En un documento de Word en mi escritorio.", "en documentos de Word separados")),
    ("Ouvre Yahoo Actualités, prends les six premiers articles et fais un résumé pour chacun d'eux.", (
        "Dans un document Word sur mon bureau.", "dans des documents Word séparés")),
    ("Open Yahoo Nieuws, pak de zes belangrijkste artikelen en maak een samenvatting van elk van hen.", (
        "In een Word-document op mijn bureaublad.", "in aparte Word-documenten")),
]
# These start the same way and are no rest of it: (the line, the state of the work).
NO_HALVES = ["In the morning I sent an email to Sam", "On my desktop there is a letter to the bank", "In the document you wrote yesterday, what is the title?",
             "In Excel, make a budget", "On YouTube, play some music", "En YouTube pon música", "بكرا عندي موعد",
             "For my presentation on Monday I need a good title"]
