"""Six made-up news articles of ordinary length, for timing and judging summaries (``docs_speed_bench.py``).

Every place, body and number here is invented; no real person, company or event is described. Each is about as
long as the text ``web.read`` hands on for a news story (3,000 to 4,000 characters).
"""
from __future__ import annotations

ARTICLES: list[tuple[str, str]] = [
    ("Harbour town votes to rebuild its sea wall after a winter of floods", """\
Harbour town votes to rebuild its sea wall after a winter of floods

The council of Port Larkin voted on Tuesday night to rebuild the town's 140-year-old sea wall, ending two years of argument over who should pay for it. The vote was 9 to 4. Work is due to start in March and to take about 26 months.

The wall failed in three places during storms in January and again in February, flooding 212 homes and 37 shops along Quay Street. No one was hurt, but the town's only pharmacy was closed for five weeks and the primary school lost its ground-floor classrooms until Easter.

Under the plan approved on Tuesday, the new wall will be 1.4 metres higher than the old one and will run for 2.3 kilometres, from the fish market to the lifeboat station. Engineers say the old wall was built for storms that came once in fifty years, and that such storms now arrive about once in eight.

The project will cost 48 million, according to the council's own estimate. The regional government will pay 60 percent. The town will borrow the rest and repay it over 30 years, which the finance committee says will add about 85 a year to the average household's local tax bill.

That figure was the main point of dispute. Councillor Mara Odenkirk, who voted against, said the estimate had already risen twice. "We were told 31 million in the first study and 40 million in the second," she said during the debate. "Nobody in this room believes 48 is the last number." She asked for an independent review of the costs before any contract is signed; the motion was defeated.

Supporters argued that waiting would cost more. The town's insurers have said that premiums for Quay Street properties will rise by a third next year unless work on the wall has begun. Two shops have already closed for good.

The design keeps the stone face of the old wall along the 600 metres that run through the historic centre, after a campaign by residents. Elsewhere it will be concrete, with a walking path on top. A proposal to add a tidal gate at the harbour mouth, which would have cost a further 19 million, was dropped.

Not everyone on the waterfront is pleased. The path on top of the wall will take away 44 parking spaces, and fishing crews say the building work will block the slipway for most of next summer. The council has promised a temporary slipway by June and says it will publish the works schedule within a month.

Construction will be put out to tender in January. The council expects to choose a contractor by the end of February.
"""),
    ("Regional rail line to reopen after 31 years, with first trains due in spring", """\
Regional rail line to reopen after 31 years, with first trains due in spring

The railway between Ashmere and Coldwater, closed to passengers since 1995, will reopen on 4 May, the transport authority for the Northern Lakes region said on Wednesday. Tickets go on sale on 1 April.

The 58-kilometre line will have six stations, two of them new. Trains will run once an hour in each direction between six in the morning and eleven at night, and the full journey will take 52 minutes. By road the same trip takes about an hour and a half, longer in summer.

Rebuilding the line took four years and cost 312 million, which is 41 million more than planned. The authority blamed the overrun on two bridges that had to be replaced rather than repaired, and on a landslip near Tarn Hollow in the second winter of the works, which closed the site for eleven weeks.

The line will be worked by five battery-electric trains, each with 160 seats. They charge from overhead wires at the two ends of the line and at Fellgate, about half way, and run on batteries in between. The authority says this cost 70 million less than putting up wires along the whole route.

Passenger numbers are forecast at 1.1 million in the first year. The authority's own business case assumes that 30 percent of those journeys would otherwise have been made by car. Critics have called the forecast optimistic: a similar line reopened in the south of the region five years ago carries about two thirds of the passengers that were predicted for it.

A single ticket for the whole route will cost 9.80, and a monthly pass 178. People under 19 will pay half. Bus timetables in Ashmere and Coldwater are being changed so that buses meet the trains, and each station will have covered bicycle parking. Only three of the six stations will have car parks.

The reopening has been sought for decades by a local campaign group, the Friends of the Lakes Line, which collected 23,000 signatures in 2017. Its chair, Ines Varga, said the group would now press for a later last train at weekends and for the freight siding at Coldwater quarry to be reconnected, which is not part of the present scheme.

Some residents along the route are less keen. People in the village of Nether Stanton, where trains will pass within 20 metres of a row of houses, have asked for a noise barrier. The authority has agreed to measure the noise for six months after opening before it decides.

Test trains begin running next week. The authority asked the public to stay off the track, which has been used as a footpath in several places since the line closed.
"""),
    ("Study of 4,200 office workers links a four-day week to fewer sick days", """\
Study of 4,200 office workers links a four-day week to fewer sick days

Workers who moved to a four-day week took fewer sick days and were less likely to quit, but did not get more work done per hour, according to a two-year study published on Thursday by researchers at the Institute for Working Life in Verran.

The study followed 4,200 employees at 61 companies that cut the working week from five days to four without cutting pay, and compared them with 3,900 employees at 58 similar companies that kept five days. It is one of the largest studies of its kind, and the first in the country to run for two full years.

Sick days fell by 23 percent in the four-day group, from an average of 7.9 days a year to 6.1. The share of employees who resigned in a year fell from 14 percent to 9 percent. In the comparison group neither figure changed much.

On output the results were mixed. Companies in the four-day group reported that total output held steady in the first year, which means more was done per hour worked. In the second year output slipped by about 3 percent on average. The researchers say the early gains came largely from shorter meetings and fewer interruptions, and that some of those habits faded.

The effect differed by kind of work. Software and design firms kept their output through both years. Call centres and accounting firms, where work arrives at a steady rate whatever the staff do, lost between 6 and 8 percent, and four of them returned to five days before the study ended.

"A four-day week is not a free lunch, and it is not a disaster either," said the lead author, Dr Tomas Elleray. "It looks like a trade: somewhat less output in some kinds of work, in exchange for staff who are healthier and who stay."

The study has limits, which the authors set out. Companies volunteered to take part, so they may have been the ones most likely to succeed. Output was reported by the companies themselves, in different ways. And nearly all the workers were in offices: the findings say nothing about shops, factories or hospitals.

Employers' groups gave the results a cautious welcome. The Federation of Small Firms said the fall in resignations was "worth real money", since replacing an employee costs a small company about a third of a year's salary, but noted that the firms that gave up were mostly small ones.

Of the 61 companies that started on four days, 52 said they would keep it. The institute plans a follow-up after five years.
"""),
    ("City to charge drivers for entering the centre from next autumn", """\
City to charge drivers for entering the centre from next autumn

Drivers will pay to enter the centre of Marlow Bay on weekdays from 1 October next year, after the city council approved a congestion charge by 31 votes to 22 on Monday. It will be the first such charge in the region.

The charge will be 7.50 a day for cars and 15 for vans and lorries, and will apply between seven in the morning and seven in the evening, Monday to Friday. It covers an area of about four square kilometres inside the ring road, where roughly 38,000 people live and 95,000 work.

Residents of the zone will pay a tenth of the charge. Electric vehicles will be exempt until the end of 2029, and so will taxis, buses, emergency vehicles and drivers with a disability permit. Cameras at 46 entry points will read number plates; there will be no barriers or booths. Payment will be by phone, online or at shops, and a driver who has not paid by midnight the next day will be fined 60.

The council expects traffic in the centre to fall by 18 percent and bus journeys to become about four minutes faster on average. It forecasts income of 21 million a year after running costs, which by law must be spent on transport. The first three years' income is promised to 40 new buses, two park-and-ride sites on the northern and eastern approaches, and 25 kilometres of cycle lanes.

Air quality was the reason given most often in the debate. Two streets in the centre have broken the legal limit for nitrogen dioxide in each of the past six years, and the city has been told by the national regulator to comply by 2028.

Opponents said the charge would hurt people who have no other way in. Councillor Dev Rasheed, who represents an eastern district with one bus an hour, called it "a tax on living in the wrong place". An amendment to delay the charge until the park-and-ride sites are open was lost by four votes. The council says the eastern site will open in September, a month before the charge starts.

Shopkeepers are divided. The Centre Traders' Association, which speaks for about 300 shops, fears losing customers to the retail parks outside the ring road, where parking is free. A survey by the association found that 41 percent of its members' customers arrive by car. A separate group of 60 cafes and restaurants supports the charge and wants more streets closed to cars altogether.

The scheme will be reviewed after 18 months. The council has said it will scrap the charge if traffic has not fallen by at least a tenth.
"""),
    ("Apple harvest is the smallest in a decade after a late frost", """\
Apple harvest is the smallest in a decade after a late frost

Growers in the Wend Valley have picked their smallest apple crop in ten years, after three nights of frost in late April killed much of the blossom. The valley's growers' cooperative put this year's harvest at 61,000 tonnes, down 38 percent from last year's 98,000.

The frost came between 24 and 26 April, when most orchards were in full flower. Temperatures fell to minus four degrees on the valley floor. Orchards on the higher slopes, where cold air drains away, lost little; some on the flat land near the river lost nine tenths of their fruit.

Early varieties were hit hardest. The crop of Summer Red, usually the first to market, was down by more than half. Late varieties, which flower a week or two afterwards, were down by about a fifth.

Prices have risen as a result. The cooperative is paying growers 0.71 a kilo for eating apples, compared with 0.52 last year, and shop prices in the region are up by about a quarter. The higher price does not make up for the missing fruit: the cooperative estimates that growers' income from apples will fall by 15 percent overall, and by far more for those on low ground.

About 420 farms in the valley grow apples, most of them family businesses with less than 20 hectares. The cooperative's director, Helga Brandt, said that around 50 of them had lost so much that they would struggle to pay for next year's pruning and spraying. The regional government has offered loans without interest for two years, but no grants.

Juice and cider makers face a different problem. They normally buy the small and marked fruit that shops will not take, and there is little of it this year because growers have been able to sell almost everything for eating. Two of the valley's five cider makers say they will produce less than half their usual amount.

The frost has revived an old argument about protection. Wind machines and sprinklers can save blossom on a cold night, but equipping a hectare costs between 9,000 and 14,000, and only about 8 percent of the valley's orchards have either. Growers who had them this year reported losses of under a tenth.

Weather records kept at the valley's research station since 1961 show that apple trees now flower about 11 days earlier than they did then, while the date of the last spring frost has moved by only four days. That leaves the blossom exposed for longer. The station's advice to growers planting new orchards is to choose higher ground and later varieties.

Picking finished last week, about ten days earlier than usual.
"""),
    ("New children's hospital opens two years late and well over budget", """\
New children's hospital opens two years late and well over budget

The Riverside Children's Hospital in Dunmore admitted its first patients on Monday, two years and three months later than planned and at a cost of 640 million, almost double the 335 million approved when the project began.

The first to move were 86 children from the old hospital on Carrow Road, taken across the city in ambulances over the course of the day with the help of 300 staff and volunteers. The emergency department opened at eight in the morning and had treated 140 children by evening. The old building, parts of which date from 1911, will close at the end of the month.

The new hospital has 380 beds, all in single rooms with a pull-down bed for a parent, compared with 290 beds at Carrow Road, most of them in wards of six. It has 16 operating theatres, a 40-bed intensive care unit and the country's first children's unit for proton beam therapy, which is to begin treating patients in the new year.

The delay had several causes, according to a report by the national audit office published in June. The design was changed after building had started, to add the proton unit and a second intensive care floor. The main contractor went out of business in the third year and it took nine months to appoint another. And inspections found faults in the fire-stopping of 2,300 wall and floor openings, all of which had to be redone.

The audit office said the health service had "consistently underestimated" both the cost and the time, and had reported the project as on schedule for more than a year after it was clear that it was not. The health minister has accepted the report's 14 recommendations and promised a new system of independent checks for building projects that cost more than 100 million.

Staffing remains a concern. The hospital needs about 3,400 staff to run at full size and has 3,050. Forty of the 380 beds, and two of the operating theatres, will stay closed until more nurses are recruited, which managers hope to do by next summer. The nurses' union says that pay, not the building, is the reason for the gap.

Parents who came on the first day were mostly impressed. Rooms have windows onto a garden, and there are 53 family rooms where parents of children in intensive care can stay for free. At Carrow Road there were nine.

The hospital serves about 1.2 million children across the eastern half of the country. Waiting lists for planned operations stand at 5,100, and managers have said the extra theatres should bring that below 3,000 within two years.
"""),
]

URLS = [f"https://news.example.com/story-{i + 1}" for i in range(len(ARTICLES))]


# --------------------------------------------------------------------------- other kinds of text (all made up)

# Two news stories in Arabic: is a summary asked for in Arabic written in Arabic, whole, with the story's own numbers?
ARABIC_ARTICLES: list[tuple[str, str]] = [
    ("بلدية ميناء اللؤلؤ تقر إعادة بناء الجسر القديم", (
        "صوّت مجلس بلدية ميناء اللؤلؤ مساء الثلاثاء بأغلبية 11 صوتاً مقابل 4 على إعادة بناء الجسر القديم الذي يربط "
        "ضفتي المدينة منذ 85 عاماً. وجاء القرار بعد أن أغلقت السلطات الجسر أمام الشاحنات في شهر مارس إثر تقرير هندسي "
        "وجد تشققات في 3 من دعاماته السبع.\n\n"
        "وتقدّر كلفة المشروع بنحو 62 مليون دينار، تتحمل الحكومة المركزية 70 في المئة منها، فيما تقترض البلدية الباقي "
        "على مدى 20 عاماً. ومن المقرر أن تبدأ الأعمال في سبتمبر وأن تستمر نحو 30 شهراً، يبقى خلالها مسار واحد مفتوحاً "
        "للسيارات الخفيفة.\n\n"
        "واعترض عدد من أصحاب المحال في شارع السوق، وعددها 140 محلاً، قائلين إن الإغلاق الجزئي سيقلص عدد الزبائن. وقال "
        "رئيس غرفة التجارة سالم العتيبي إن المبيعات تراجعت بنحو الربع منذ منع الشاحنات. في المقابل قالت رئيسة البلدية "
        "هدى المنصوري إن تأجيل المشروع سيرفع كلفته، مشيرة إلى أن التقدير الأول قبل ثلاث سنوات كان 48 مليون دينار.\n\n"
        "ووعدت البلدية بتشغيل عبّارة مجانية كل 15 دقيقة خلال فترة الأعمال، وبنشر الجدول الزمني المفصل قبل نهاية "
        "يوليو. ولم يُحسم بعد مصير الواجهة الحجرية التاريخية للجسر، إذ ستعرض لجنة التراث رأيها الشهر المقبل.")),
    ("دراسة: الدوام المرن يخفض الغياب في المدارس الثانوية", (
        "نشر مركز أبحاث التعليم في مدينة الريحان يوم الخميس دراسة استمرت عامين وشملت 9,400 طالب في 36 مدرسة ثانوية "
        "بدأت يومها الدراسي في الساعة التاسعة بدلاً من السابعة والنصف، وقارنتهم بـ 8,900 طالب في 34 مدرسة أبقت على "
        "الموعد القديم.\n\n"
        "ووجدت الدراسة أن أيام الغياب انخفضت في المدارس التي أخّرت الدوام بنسبة 18 في المئة، من 11.2 يوماً في السنة "
        "إلى 9.2 يوماً في المتوسط، وأن نسبة الطلاب المتأخرين عن الحصة الأولى تراجعت من 21 في المئة إلى 12 في المئة. "
        "أما العلامات فتحسنت قليلاً في الرياضيات، بمعدل 2 في المئة، ولم تتغير في اللغات.\n\n"
        "ونبّه الباحثون إلى حدود الدراسة: المدارس تطوعت للمشاركة، ومعظمها في المدن، ولم تُقَس ساعات نوم الطلاب مباشرة "
        "بل عبر استبيانات. وقالت الباحثة الرئيسية الدكتورة ليلى الحداد إن النتائج مشجعة لكنها لا تكفي للتعميم على "
        "المدارس الريفية التي يعتمد طلابها على حافلات مشتركة.\n\n"
        "وأبلغت 29 مدرسة من أصل 36 أنها ستُبقي على الموعد الجديد، فيما عادت 7 مدارس إلى الموعد القديم بسبب صعوبة "
        "تنسيق النقل. ويعتزم المركز متابعة الطلاب أنفسهم حتى نهاية المرحلة الثانوية.")),
]

# Three sheets as office.excel_read hands them over (rows of cells): does a summary state only numbers that are in the
# data, or does it add totals and percentages of its own?
SHEETS: list[tuple[str, list[list[object]]]] = [
    ("Sales by region", [
        ["Region", "Jan", "Feb", "Mar", "Apr", "May", "Jun"],
        ["North", 41200, 43850, 40100, 46700, 48900, 51300],
        ["South", 38900, 36400, 33100, 30800, 29500, 27900],
        ["East", 22400, 22900, 24100, 23800, 25600, 26200],
        ["West", 51800, 50200, 52700, 49900, 53400, 54100],
        ["Online", 12300, 14800, 17900, 21500, 26400, 31800],
    ]),
    ("Project tasks", [
        ["Task", "Owner", "Status", "Planned hours", "Hours so far", "Due"],
        ["Survey the site", "Team A", "Done", 40, 44, "3 March"],
        ["Draw the plans", "Team A", "Done", 120, 131, "28 March"],
        ["Order the steel", "Team B", "Late", 16, 9, "4 April"],
        ["Pour the foundations", "Team C", "In progress", 200, 76, "30 April"],
        ["Inspect the wiring", "Team B", "Not started", 24, 0, "12 May"],
        ["Hand over", "Team A", "Not started", 8, 0, "30 May"],
    ]),
    ("Budget and actual", [
        ["Item", "Budget", "Actual", "Note"],
        ["Rent", 18000, 18000, ""],
        ["Salaries", 96000, 101500, "two months of overtime"],
        ["Travel", 7500, 3200, "conference cancelled"],
        ["Software", 5400, 6900, "new licences in April"],
        ["Training", 4000, 0, "moved to next year"],
        ["Repairs", 2500, 8700, "roof leak in February"],
    ]),
]

# Two documents of the kind people attach to an email.
FILES: list[tuple[str, str]] = [
    ("Library opening hours proposal.docx", (
        "Proposal: longer opening hours at the Marlow Street library\n\n"
        "The library is open 46 hours a week, from 9 to 5 on weekdays and 9 to 3 on Saturdays. A count at the door in "
        "October found 1,840 visits a week, of which 37 percent fell in the last two hours of the day. On 14 of the 22 "
        "weekdays counted, people were still waiting for a study desk at closing time.\n\n"
        "We propose to stay open until 8 on Tuesdays and Thursdays and until 5 on Saturdays, 8 more hours a week. This "
        "needs one more part-time assistant, at 14,600 a year, and about 1,900 a year for heating and light. The two "
        "evening sessions would be staffed by one librarian and one assistant.\n\n"
        "The friends of the library have offered 6,000 toward the first year. The rest, 10,500, is asked of the "
        "council's community fund. If the fund says no, the proposal falls back to the Saturday hours alone, which "
        "cost 4,300 a year.\n\n"
        "We ask the committee to decide at its meeting on 12 January, so that the new hours can start on 1 March. A "
        "review after six months would count visits again and ask users whether the evenings are the right ones.")),
    ("Notes of the tenants meeting.txt", (
        "Tenants' meeting, 9 November, 19 people present, chaired by Ines Okafor.\n\n"
        "1. Heating. The boiler failed twice in October, for 3 days and for 5 days. The landlord's agent said a new "
        "boiler is ordered and will be fitted in the week of 24 November. Tenants on the top floor asked for electric "
        "heaters until then; the agent agreed to supply 8.\n\n"
        "2. Bins. The council now collects every two weeks instead of weekly. The yard has 6 bins and they overflow by "
        "the second week. It was agreed to ask the agent for 3 more bins and to put a notice up about flattening "
        "boxes. Tom Whitlow will write the notice.\n\n"
        "3. Rent. The agent confirmed the rise of 4 percent from 1 January. Several tenants said the rise should wait "
        "until the boiler works. No vote was taken; the chair will put this to the landlord in writing by 16 "
        "November.\n\n"
        "4. Next meeting: 11 January at 7 in the ground-floor hall. Anyone who wants a point on the agenda tells the "
        "chair by 4 January.")),
]
