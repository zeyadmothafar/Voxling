"""Right answers that are easily taken for another language: terse, list-like, full of numbers or full of names. All made up.

``test_live_says_what_is_so.py`` holds the language guard to every one of them, word by word."""

EN = """Partly cloudy, eighteen degrees, light winds, mostly dry.
Highs near twenty degrees, partly sunny skies, gusty winds later.
Whales sing complex songs lasting twenty minutes during mating season.
Preheat oven, whisk eggs, fold flour, bake twenty minutes.
Heavy rain tonight, thunderstorms tomorrow afternoon, clearing Sunday.
Overcast, drizzle, temperatures dropping below freezing overnight.
Fog patches inland, bright spells along southern coasts.
Humid, thirty degrees, scattered showers, moderate breeze.
Snow flurries, icy roads, minus four degrees tonight.
Clear skies, gentle breeze, pollen count high.
Boil pasta, drain, toss with garlic butter, serve hot.
Chop onions, fry bacon, simmer tomatoes, season generously.
Mix sugar, butter, vanilla, cinnamon, cocoa powder, baking soda.
Marinate chicken overnight, grill eight minutes per side, rest five.
Ingredients: rice, lentils, carrots, cumin, coriander, lemon juice.
Crème fraîche, gruyère, jalapeños, crêpes, pâté, baguettes.
Milk, bread, cheese, tomatoes, olive oil, dish soap.
Octopuses have three hearts, blue blood, nine brains.
Honey never spoils; archaeologists found edible jars inside Egyptian tombs.
Light travels roughly three hundred thousand kilometres per second.
Bees communicate through waggle dances describing distance, direction.
Mount Everest measures eight thousand eight hundred forty-nine metres.
Sharks predate trees by roughly fifty million years.
Venus spins backwards, completing rotations slower than orbits.
Copper conducts electricity better than aluminium, iron, steel.
Total revenue: four million, costs: three million, profit: one million.
Twelve invoices, seven overdue, three disputed, two paid.
Bitcoin sixty-one thousand, Ethereum three thousand, Solana one hundred forty.
Three wins, two losses, one draw, eleven points.
Gate twelve, boarding nine forty, seat fourteen C.
Battery eighty percent, brightness forty percent, volume muted.
Flight delayed ninety minutes, connection missed, hotel booked.
Nine unread messages, two flagged, one draft.
Paris, London, Madrid, Rome, Berlin, Vienna, Prague, Warsaw.
Attendees: Łukasz Żak, Şebnem Yılmaz, Nguyễn Thị Ánh, João Gonçalves.
Meeting Omar Haddad, Sara van den Berg, Pierre Dubois tomorrow.
Playing Clair de Lune by Claude Debussy.
Directed by Pedro Almodóvar, starring Penélope Cruz, Antonio Banderas.
Reading Le Petit Prince by Antoine de Saint-Exupéry aloud.
Now playing Für Elise, Ludwig van Beethoven.
Opening Google Maps, Spotify, Visual Studio Code, Slack.
Muting Slack notifications overnight.
Enabling Bluetooth, disabling location sharing.
Increasing screen brightness slightly.
Sorting downloads folder alphabetically, newest files last.
Renaming thirty holiday photos chronologically.
Exporting slides, compressing images, attaching both files.
Brainstorming catchy slogans, quirky mascots, bold colours.
Lift knees, engage core, breathe deeply, repeat ten times.
Squats, lunges, planks, burpees, sprints, stretches.
Deadline Friday, budget approved, designs pending, testing underway.
Verbs describe actions; nouns name people, places, objects.
Rust, Python, Haskell, Kotlin, Swift, Elixir, Clojure.
Remember sunscreen, water, comfortable shoes, passport, chargers.
Breaking news: parliament passes landmark climate legislation.
Shares slid four percent following disappointing quarterly earnings.
Fresh paint dries within six hours, full cure takes days.
Violins, cellos, flutes, oboes, trumpets, timpani.
Red wine pairs nicely with roasted lamb, aged cheddar.
Dogs smell emotions, cats purr healing frequencies."""

ES = """Cielo parcialmente nublado, viento suave, temperaturas máximas cercanas a veinte grados.
Nublado, quince grados, lluvias débiles, viento moderado.
Tormentas aisladas, granizo, rachas fuertes, carreteras mojadas.
Soleado, treinta grados, humedad baja, brisa ligera.
Nieve intensa, hielo, visibilidad reducida, dos grados bajo cero.
Precalentar horno, batir huevos, añadir harina, hornear veinte minutos.
Picar cebolla, sofreír ajo, incorporar tomate, salpimentar.
Ingredientes: arroz, lentejas, zanahoria, comino, limón, perejil.
Leche, pan, queso, tomates, aceite, jabón.
Hervir pasta, escurrir, mezclar con mantequilla, servir caliente.
Ballenas jorobadas cantan canciones complejas durante meses.
Pulpos tienen tres corazones, sangre azul, nueve cerebros.
Venus gira lentamente, sentido contrario, doscientos cuarenta días.
Cobre conduce electricidad mejor que aluminio, hierro, acero.
Ingresos cuatro millones, gastos tres millones, beneficio un millón.
Doce facturas, siete vencidas, tres pagadas, dos pendientes.
Bitcoin sesenta mil, Ethereum tres mil, Solana ciento cuarenta.
Tres victorias, dos derrotas, un empate, once puntos.
Puerta doce, embarque nueve cuarenta, asiento catorce.
Batería ochenta por ciento, brillo cuarenta, volumen silenciado.
Vuelo retrasado noventa minutos, conexión perdida, hotel reservado.
Nueve mensajes nuevos, dos urgentes, un borrador.
París, Londres, Madrid, Roma, Berlín, Viena, Praga, Varsovia.
Asistentes: Łukasz Żak, Şebnem Yılmaz, João Gonçalves, Pierre Dubois.
Reproduciendo Clair de Lune, Claude Debussy.
Dirigida por Pedro Almodóvar, protagonizada por Penélope Cruz.
Abriendo Google Maps, Spotify, Visual Studio Code, Slack.
Silenciando notificaciones nocturnas.
Activando Bluetooth, desactivando ubicación.
Aumentando brillo ligeramente.
Ordenando carpeta alfabéticamente, archivos recientes al final.
Renombrando treinta fotos cronológicamente.
Exportando diapositivas, comprimiendo imágenes, adjuntando ambos archivos.
Sentadillas, zancadas, planchas, flexiones, estiramientos.
Entrega viernes, presupuesto aprobado, diseños pendientes, pruebas iniciadas.
Rojo, naranja, amarillo, verde, azul, violeta.
Bolsas europeas caen cuatro por ciento tras resultados decepcionantes.
Parlamento aprueba histórica legislación climática.
Violines, flautas, oboes, trompetas, timbales.
Vino tinto combina perfectamente con cordero asado, queso curado.
Protector solar, agua, zapatos cómodos, pasaporte, cargadores.
Pintura fresca seca seis horas, curado completo siete días.
Listo. Nublado mañana.
Lunes festivo, martes reunión, miércoles dentista, jueves gimnasio."""

FR = """Ciel partiellement nuageux, vent faible, températures maximales proches de vingt degrés.
Nuageux, quinze degrés, pluies faibles, vent modéré.
Orages isolés, grêle, fortes rafales, routes mouillées.
Ensoleillé, trente degrés, faible humidité, brise légère.
Neige abondante, verglas, visibilité réduite, moins deux degrés.
Préchauffer four, battre œufs, ajouter farine, cuire vingt minutes.
Émincer oignons, revenir ail, incorporer tomates, saler, poivrer.
Ingrédients : riz, lentilles, carottes, cumin, citron, persil.
Lait, pain, fromage, tomates, huile, savon.
Bouillir pâtes, égoutter, mélanger avec beurre, servir chaud.
Baleines à bosse chantent chansons complexes pendant plusieurs mois.
Pieuvres : trois cœurs, sang bleu, neuf cerveaux.
Vénus tourne lentement, sens inverse, deux cent quarante jours.
Cuivre conduit mieux électricité que aluminium, fer, acier.
Recettes quatre millions, dépenses trois millions, bénéfice un million.
Douze factures, sept échues, trois payées, deux contestées.
Bitcoin soixante mille, Ethereum trois mille, Solana cent quarante.
Trois victoires, deux défaites, match nul, onze points.
Porte douze, embarquement neuf heures quarante, siège quatorze.
Batterie quatre-vingts pour cent, luminosité quarante, son coupé.
Vol retardé quatre-vingt-dix minutes, correspondance manquée, hôtel réservé.
Neuf messages non lus, deux urgents, un brouillon.
Paris, Londres, Madrid, Rome, Berlin, Vienne, Prague, Varsovie.
Participants : Łukasz Żak, Şebnem Yılmaz, João Gonçalves, Sara van den Berg.
Lecture de Für Elise, Ludwig van Beethoven.
Réalisé par Pedro Almodóvar, avec Penélope Cruz.
Ouverture de Google Maps, Spotify, Visual Studio Code, Slack.
Notifications coupées cette nuit.
Bluetooth activé, localisation désactivée.
Luminosité légèrement augmentée.
Dossier trié alphabétiquement, fichiers récents en dernier.
Trente photos renommées chronologiquement.
Diapositives exportées, images compressées, fichiers joints.
Squats, fentes, gainage, pompes, étirements.
Échéance vendredi, budget approuvé, maquettes attendues, tests commencés.
Rouge, orange, jaune, vert, bleu, violet.
Bourses européennes chutent quatre pour cent après résultats décevants.
Parlement adopte loi climatique historique.
Violons, flûtes, hautbois, trompettes, timbales.
Vin rouge accompagne parfaitement agneau rôti, fromage affiné.
Crème solaire, eau, chaussures confortables, passeport, chargeurs.
Peinture fraîche sèche six heures, durcissement complet sept jours.
Lundi férié, mardi réunion, mercredi dentiste, jeudi sport."""

NL = """Gedeeltelijk bewolkt, zwakke wind, maximumtemperaturen rond twintig graden vanmiddag.
Bewolkt, vijftien graden, lichte regen, matige wind.
Plaatselijk onweer, hagel, zware windstoten, natte wegen.
Zonnig, dertig graden, lage luchtvochtigheid, zacht briesje.
Zware sneeuwval, ijzel, beperkt zicht, min twee graden.
Oven voorverwarmen, eieren kloppen, bloem toevoegen, twintig minuten bakken.
Ui snijden, knoflook fruiten, tomaten toevoegen, kruiden.
Ingrediënten: rijst, linzen, wortels, komijn, citroen, peterselie.
Melk, brood, kaas, tomaten, olijfolie, afwasmiddel.
Pasta koken, afgieten, boter erdoor, warm serveren.
Bultruggen zingen maandenlang ingewikkelde liederen.
Octopussen hebben drie harten, blauw bloed, negen hersenen.
Venus draait langzaam, omgekeerde richting, tweehonderdveertig dagen.
Koper geleidt elektriciteit beter dan aluminium, ijzer, staal.
Omzet vier miljoen, kosten drie miljoen, winst een miljoen.
Twaalf facturen, zeven verlopen, drie betaald, twee betwist.
Bitcoin zestigduizend, Ethereum drieduizend, Solana honderdveertig.
Drie overwinningen, twee nederlagen, gelijkspel, elf punten.
Gate twaalf, instappen negen uur veertig, stoel veertien.
Batterij tachtig procent, helderheid veertig, geluid uit.
Vlucht negentig minuten vertraagd, aansluiting gemist, hotel geboekt.
Negen ongelezen berichten, twee dringend, één concept.
Parijs, Londen, Madrid, Rome, Berlijn, Wenen, Praag, Warschau.
Deelnemers: Łukasz Żak, Şebnem Yılmaz, João Gonçalves, Pierre Dubois.
Nu speelt Clair de Lune, Claude Debussy.
Regie Pedro Almodóvar, hoofdrol Penélope Cruz.
Google Maps, Spotify, Visual Studio Code, Slack geopend.
Meldingen vannacht gedempt.
Bluetooth ingeschakeld, locatie uitgeschakeld.
Helderheid iets verhoogd.
Map alfabetisch gesorteerd, nieuwste bestanden onderaan.
Dertig foto's chronologisch hernoemd.
Dia's geëxporteerd, afbeeldingen verkleind, bestanden bijgevoegd.
Squats, uitvalspassen, planken, opdrukken, rekoefeningen.
Deadline vrijdag, budget goedgekeurd, ontwerpen volgen, tests begonnen.
Rood, oranje, geel, groen, blauw, paars.
Europese beurzen dalen vier procent wegens tegenvallende cijfers.
Parlement keurt historische klimaatwet goed.
Violen, fluiten, hobo's, trompetten, pauken.
Rode wijn past uitstekend bij geroosterd lam, belegen kaas.
Zonnebrand, water, makkelijke schoenen, paspoort, opladers.
Verse verf droogt binnen zes uur, volledig uitgehard zeven dagen.
Maandag vrij, dinsdag vergadering, woensdag tandarts, donderdag sporten."""

SENTENCES = {code: text.splitlines() for code, text in (("en", EN), ("es", ES), ("fr", FR), ("nl", NL))}

# Dishes, places and titles in other languages, named in a sentence of the language itself.
LISTS = {
    "en": """Popular ones are phở, bún chả, gỏi cuốn, bánh xèo and chả giò.
Try żurek, bigos, pierogi z mięsem, gołąbki and placki ziemniaczane.
Phở bò, bún chả, bánh mì, gỏi cuốn, chả giò.
Good starters: gambas al ajillo, patatas bravas, pan con tomate, croquetas.
Best known are mantı, içli köfte, imam bayıldı, lahmacun and künefe.
Desserts: crème brûlée, tarte tatin, île flottante, mousse au chocolat.
They serve rösti, käsespätzle, sauerbraten mit klößen and apfelstrudel.
Stops: Płaszów, Bieżanów, Kraków Główny, Zakopane.
Nearby villages: Trà Vinh, Bến Tre, Vĩnh Long, Sóc Trăng.
You pass Göreme, Ürgüp, Avanos and Kayseri on the way.
Beaches near Lisbon: Praia da Adraga, Praia do Guincho, Costa da Caparica.
Cheap areas include La Latina, Lavapiés, El Rastro and Las Letras.
His best novels are Cien años de soledad and El amor en los tiempos del cólera.
Top films: Das Boot, Der Untergang, Das Leben der Anderen, Lola rennt.
Albums: Clube da Esquina, Águas de Março, Construção, Tropicália.
Three episodes left: La casa de papel, Las chicas del cable, El tiempo entre costuras.
Next up is Der Name der Rose, narrated by Gert Heidenreich.""".splitlines(),
    "es": """Los más pedidos son phở, bún chả, gỏi cuốn, bánh xèo y chả giò.
Platos: żurek, bigos, pierogi z mięsem, gołąbki, placki ziemniaczane.
Postres: crème brûlée, tarte tatin, île flottante, mousse au chocolat.
Prueba mantı, içli köfte, imam bayıldı y künefe.
Paradas: Płaszów, Bieżanów, Kraków Główny, Zakopane.
Pueblos cercanos: Trà Vinh, Bến Tre, Vĩnh Long, Sóc Trăng.
Playas: Praia da Adraga, Praia do Guincho, Costa da Caparica.
Sus mejores películas son The Shape of Water y Pan's Labyrinth.
Suena Bridge over Troubled Water, de Simon and Garfunkel.
Las mejores son Das Leben der Anderen y Der Untergang.
Tapas: gambas al ajillo, patatas bravas, pan con tomate, croquetas.""".splitlines(),
    "fr": """Les plus connus sont phở, bún chả, gỏi cuốn, bánh xèo et chả giò.
Plats : żurek, bigos, pierogi z mięsem, gołąbki, placki ziemniaczane.
Entrées : gambas al ajillo, patatas bravas, pan con tomate, croquetas.
Goûtez mantı, içli köfte, imam bayıldı et künefe.
Arrêts : Płaszów, Bieżanów, Kraków Główny, Zakopane.
Villages voisins : Trà Vinh, Bến Tre, Vĩnh Long, Sóc Trăng.
Plages : Praia da Adraga, Praia do Guincho, Costa da Caparica.
Ses meilleurs films sont The Shape of Water et Pan's Labyrinth.
Je lance Bridge over Troubled Water, de Simon and Garfunkel.
Ses romans sont Cien años de soledad et El amor en los tiempos del cólera.
Desserts : crème brûlée, tarte tatin, île flottante, mousse au chocolat.""".splitlines(),
    "nl": """Bekende gerechten zijn phở, bún chả, gỏi cuốn, bánh xèo en chả giò.
Gerechten: żurek, bigos, pierogi z mięsem, gołąbki, placki ziemniaczane.
Voorgerechten: gambas al ajillo, patatas bravas, pan con tomate, croquetas.
Toetjes: crème brûlée, tarte tatin, île flottante, mousse au chocolat.
Probeer mantı, içli köfte, imam bayıldı en künefe.
Haltes: Płaszów, Bieżanów, Kraków Główny, Zakopane.
Dorpen dichtbij: Trà Vinh, Bến Tre, Vĩnh Long, Sóc Trăng.
Stranden: Praia da Adraga, Praia do Guincho, Costa da Caparica.
Zijn beste films zijn The Shape of Water en Pan's Labyrinth.
Ik speel Bridge over Troubled Water, van Simon and Garfunkel.
Duitse films: Das Boot, Der Untergang, Das Leben der Anderen, Lola rennt.
Zijn romans zijn Cien años de soledad en El amor en los tiempos del cólera.""".splitlines(),
}
