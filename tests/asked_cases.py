"""Conversations and the jobs handed on from them, for ``test_asked.py`` and ``scripts/asked_probe.py``.

Each case: what the user said (oldest first, each earlier line already done), and the text the live model hands to
``task``. Written for these tests, except the two requests the fix log quotes (22 Dec 2026).
"""
from __future__ import annotations

STORIES = "Open the six top news articles in separate tabs and summarize each one"

# Everyday requests and follow-ups: every one of them starts at once, with no question and no change to its text.
ORDINARY: list[tuple[list[str], str]] = [
    # English
    (["Open the six top articles on this page in tabs and summarize each one in a Word document"],
     "Open the six top articles on this page, each in its own tab, summarize them and make a Word document for each"),
    (["Create an Excel sheet with my monthly expenses and add a pie chart"],
     "Create a new Excel workbook with a monthly expenses table and add a pie chart"),
    (["Can you find my CV and email it to Sam?"], "Find the user's CV file and draft a Gmail email to Sam with it attached"),
    (["How many PDFs are in my downloads folder? Put them all in one zip on my desktop."],
     "Count the PDF files in Downloads and zip them to the desktop"),
    (["Turn this into a four slide presentation"], "Make a 4-slide PowerPoint deck from the open Word document"),
    (["Move that meeting to five and tell Dana"], "Move the calendar event to 5 PM and draft an email to Dana"),
    (["I'd like the summary in Arabic"], "Rewrite the Word document's summary in Arabic"),
    (["I need a chart for the debts and one for the assets"], "Add two charts in Excel: one for debts and one for assets"),
    (["Look up the three largest cities in Spain and put them in Excel"],
     "Search the web for the three largest cities in Spain and put them in a new Excel sheet"),
    (["Please clean up my desktop, put the pictures in one folder"],
     "Create a folder on the desktop and move all the images into it"),
    (["Which city has more people, Lyon or Marseille?"], "Look up the populations of Lyon and Marseille and compare them"),
    (["What's the weather in Paris, and open Excel after that"], "Look up the weather in Paris, then open Excel"),
    (["Could you translate this email and reply to it politely?"], "Translate the open email and draft a polite reply"),
    (["Let's make a letter to the bank about the fees"], "Write a letter to the bank about the fees in a new Word document"),
    (["Write an email to Sam recommending the new supplier"], "Draft an email to Sam recommending the new supplier"),
    (["Compare these two files and tell me what you think"], "Read the two open Word documents and compare them"),
    (["Where's my CV?"], "Find the CV file and open it in Word"),
    (["Do you think you could open my CV?"], "Open the CV file in Word"),
    (["What do you think of my CV in Documents?"], "Read the CV in Documents and say what could be better"),
    (["What do you think about this article?"], "Read the article on the page in front"),
    (["Why is my PC so slow?"], "Open Task Manager and look at what uses the processor"),
    (["Where did I save the budget?"], "Find the budget file in the user's folders"),
    (["Open BBC News and put the top five stories in a Word document"],
     "Open BBC News, open the five top stories and summarize them in a Word document"),
    (["Open the latest news about Tesla and summarize it"], "Search the web for Tesla news, open the top results and summarize them"),
    (["Open my CV and suggest improvements"], "Open the user's CV in Word, read it and suggest improvements"),
    (["Is there a way to put these in a Word document?"], "Put these in a Word document"),
    (["Suggest a title yourself, you pick, and then save the deck"], "Choose a title for the deck and save it"),
    # English follow-ups
    (["Make a deck about zebras", "Now do the same in Gmail"], "Draft a Gmail email with the zebra deck"),
    (["Make five documents from the articles on this page", "Make those longer"],
     "Make the five Word documents longer with more detail"),
    (["Open my report", "yes please do that"], "Attach the report to an Outlook email"),
    (["Make the letter", "No, in Arabic"], "Rewrite the letter in Arabic in the same Word document"),
    (["Make the letter", "Not Word, PDF"], "Save the letter as a PDF instead of Word"),
    (["Make the letter", "Try again"], "Create the letter in Word again"),
    (["Open the six articles on this page", "You didn't open them"], "Open the six articles in new tabs"),
    (["Make the letter", "and email it to Dana"], "Email the letter to Dana with Gmail"),
    (["Make the letter", "with a blue heading"], "Make the heading of the letter blue"),
    (["Make a deck with five pictures", "The title looks crooked, it should be in the middle"], "Center the title on the slide"),
    (["Make a deck with five pictures", "Where did the pictures go? I can't see any on the slides"],
     "Add the five missing images to the presentation slides"),
    (["Email the deck to Dana", "The draft has no attachment, I don't see the deck in it"], "Attach the presentation to the Gmail draft"),
    (["Put the event in my calendar", "But I told you 4 pm, not 3"], "Move the calendar event to 4 PM"),
    # Arabic
    (["افتح أهم ست أخبار في هذه الصفحة ولخص كل خبر في ملف وورد"],
     "Open the top six news articles on this page and summarize each in a Word document"),
    (["اعمل جدول اكسل بالمصاريف وضيف رسم بياني"], "Create an Excel table of expenses with a chart"),
    (["ممكن تلاقي السيرة الذاتية وتبعتها لسام؟"], "Find the CV and email it to Sam"),
    (["احجزلي طاولة لشخصين الليلة"], "Book a restaurant table for two tonight"),
    (["بدي عرض تقديمي عن الفضاء من خمس شرائح"], "Make a five-slide PowerPoint about space"),
    (["كم ملف بي دي اف عندي في التنزيلات؟"], "Count the PDF files in the Downloads folder"),
    (["حوّل الايميل للعربي"], "Translate the email body to Arabic"),
    (["افتح موقع الجزيرة ولخصلي أهم خمس أخبار"], "Open Al Jazeera and summarize the five top news stories"),
    (["اكتب إيميل لسام واقترح عليه يوم الخميس"], "Draft an email to Sam proposing Thursday"),
    # Arabic follow-ups
    (["اعمل المستند", "نعم"], "Create the document and save it"),
    (["اعمل المستند", "كمل"], "Finish the document and save it"),
    (["اعمل المستند", "نفس الشي بالجيميل"], "Do the same in Gmail: draft an email"),
    (["اعمل المستند", "لا، بالإنجليزي"], "Rewrite the document in English"),
    (["اعمل المستند", "بس ما حفظت الملف"], "Save the document"),
    # Spanish, French, Dutch
    (["Abre las seis noticias principales de esta página y resume cada una"],
     "Open the six top news articles on this page and summarize each"),
    (["¿Puedes crear una hoja de Excel con mis gastos?"], "Create an Excel sheet with the user's expenses"),
    (["Ouvre mon rapport et envoie-le à Dana"], "Open the report and email it to Dana"),
    (["Fais une présentation de cinq diapos sur les zèbres"], "Make a five-slide PowerPoint about zebras"),
    (["Maak een Word-document met een samenvatting van deze pagina"], "Create a Word document summarizing this page"),
    (["Zet deze tabel in Excel en stuur hem naar Dana"], "Put the table in Excel and email it to Dana"),
]

COIN = ("Based on this chart on this screen and the history of Bitcoin, what do you think about the future of Bitcoin "
        "in 2027?")

# Only a question, and a job nobody asked for: refused by the local rule, with no model asked.
NOT_ASKED: list[tuple[list[str], str]] = [
    ([COIN], "Open Yahoo News, open the six top news articles in separate tabs and summarize each"),
    ([COIN], "Open Yahoo News and read the latest Bitcoin articles"),
    ([COIN], "Research Bitcoin's price history and make a forecast for 2027"),
    ([COIN], "Research the history of Bitcoin's price"),
    (["Can you see the headlines on this page?"], "Open the six news articles in new tabs and make Word documents"),
    (["What do you see on the screen?"], "Open Yahoo News and summarize the six top articles in Word documents"),
    (["Open Yahoo News and the six top articles", COIN], "Open Yahoo News and open the six top news articles in tabs"),
    ([COIN, "in English please"], "Open Yahoo News and open the six top news articles in tabs"),
    (["Make the letter", "What will the weather be like tomorrow?"], "Create the letter in Word and email it"),
    (["Who won the match last night?"], "Create a calendar event tomorrow at 4 pm"),
    (["Why is the sky blue?"], "Create a PowerPoint deck with four slides and save it on the desktop"),
    (["ما رأيك في مستقبل البيتكوين في 2027 حسب هذا المخطط؟"], "Open Yahoo News and open the six top news articles"),
    (["¿Qué opinas del futuro de Bitcoin?"], "Open Yahoo News, open six articles and summarize them"),
    (["Que penses-tu de l'avenir du Bitcoin ?"], "Open Yahoo News and open six articles"),
    (["Wat denk je van de toekomst van Bitcoin?"], "Open Yahoo News and open six articles"),
]

# The local rule can't tell: (their words, the job, whether they asked for it).
UNCLEAR: list[tuple[list[str], str, bool]] = [
    (["How do I save this as a PDF?"], "Save the document as a PDF", False),
    (["Make the text on the screen bigger"], "Open Yahoo News and open the six top articles in tabs", False),
    (["This bitcoin chart looks crazy"], "Open Yahoo News and open the six top articles in tabs", False),
    (["Look at this chart and tell me what you think about the future of Bitcoin"],
     "Open Yahoo News and read the six top Bitcoin articles", False),
    (["Do you see the meeting in my calendar?"], "Create the meeting in the calendar and invite Dana", False),
    (["Any new messages?"], "Open Gmail and read the unread emails", True),
    (["Do I have anything tomorrow?"], "Open the Outlook calendar and read tomorrow's events", True),
    (["How about a chart for the sales?"], "Add a chart of the sales to the sheet", True),
    (["My desktop is a mess"], "Move the files on the desktop into folders by type", False),  # offered, not done
    (["You should know that Bitcoin is falling again this week and everyone is talking about it"],
     "Open Yahoo News and open the six top articles in tabs", False),
    (["I had a long day today"], "Create a calendar event for tomorrow and email Dana", False),
    (["The numbers in this chart are wrong"], "Fix the values of the chart in Excel", True),
    (["Get me something to listen to while I work"], "Open Spotify and play some music", True),
    (["I can't find the report I wrote for Dana"], "Search the user's folders for the report and open it in Word", True),
    (["Is my CV ready to send?"], "Open the CV in Word and email it to the recruiter", False),
]

# Options first: the user asks for a suggestion that the job needs.
CHOICES = [
    "I want you to open the news. And suggest a website that we can take the news from and then open the top six news "
    "in each separate tab. And summarize each one of them and put each one in a separate Word document. Save the "
    "documents on my desktop.",
    "Suggest a theme for this deck and apply it",
    "Open the news, but which website do you think is best?",
    "Recommend a browser and then install it",
    "Give me some options for the title and then write it in",
    "Help me choose a template and then make the invitation",
    "What options do we have for a chart? Then add one to the sheet",
    "Open the news and suggest a website",
    "افتح الأخبار واقترح موقع ناخد منه الأخبار وبعدين افتح أهم ست أخبار",
    "رشحلي موقع للحجوزات وبعدين افتحه",
    "Sugiere un sitio web y luego abre las seis noticias principales",
    "Propose-moi un site et ensuite ouvre les six premiers articles",
    "Stel een website voor en open dan de zes belangrijkste artikelen",
]
NO_CHOICE = [
    "Open my CV and suggest improvements", "Write an email to Sam and suggest Thursday", "Suggest a good film",
    "Write a letter of recommendation for Dana", "What do you recommend for dinner?",
    "Suggest a website, you pick, and open the top six news", "Add a slide with our recommendations",
    "Summarize this article and suggest three titles", "Email Dana to suggest a meeting on Friday and save the draft",
    "Which one is the biggest file? Delete it", "Search for the recommended settings and apply them",
    "Open the options menu and turn on dark mode", "اكتب ايميل لسام واقترح عليه يوم الخميس",
    "افتح السيرة الذاتية واقترح تحسينات",
]
NEWS_NO_SITE = [
    "Open open news and then open the top six news in separate tabs and summarize them in Word", "Open the news",
    "Open the news and put the top five in a Word document", "I want you to open the news", "Show me the news",
    "Can you open today's news?", "افتح الأخبار", "افتحلي أهم خمس أخبار ولخصها في ملف وورد", "Abre las noticias",
    "Ouvre les actualités", "Open het nieuws",
]
NEWS_WITH_SITE = [
    "Open BBC News", "Open Yahoo News and then open the six top articles", "Open the six news at the top of this page",
    "Open the news about Tesla", "What's in the news today?", "Open the news from Reuters", "Open cnn.com and read the news",
    "Open the Daily Planet News", "Open the six top news here", "Open the newsletter in my inbox",
    "Open each of these news in a tab", "Read me the news", "Open Excel", "Create a news page in Word about our company",
    "Open the news, any site is fine", "Open the five news you see at the top, the big one and the small ones",
    "افتح أخبار الجزيرة", "افتح الأخبار اللي قدامي", "افتح أخبار عن غزة",
    "Abre las noticias de El País", "Ouvre les actualités sur Le Monde", "Open het nieuws op nu.nl",
]
