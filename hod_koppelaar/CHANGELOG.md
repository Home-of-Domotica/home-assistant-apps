# Wijzigingen Koppelaar

Te zien in het beheer, naast de knop Bijwerken. Nieuwste versie bovenaan.

## 2.4.0 (26-12-2026)
Hoort bij Monitoring 5.3.0.
- SolarEdge: leest ook de ingestelde vermogensgrens, en waar aanwezig de reeksen panelen, een SolarEdge-meter en een batterij. Wat een omvormer niet heeft wordt overgeslagen. Er wordt alleen gelezen, over dezelfde ene verbinding.

## 2.3.0 (26-12-2026)
- Naar een ander adres: de Koppelaar kan vanuit het beheer overgezet worden naar het nieuwe adres van Monitoring. Hij probeert dat adres eerst, en blijft waar hij is als het niet werkt.
- Werkt het nieuwe adres later een kwartier lang niet en het eerdere adres wel, dan gaat hij vanzelf terug en meldt hij dat. Er gaan geen metingen verloren.
- Alleen een beveiligd adres binnen hetzelfde domein mag. Ook iemand die Monitoring zou overnemen, kan de Koppelaar zo niet ergens anders heen sturen.
- `hod-koppelaar status` laat het adres zien. In alle teksten heet het EMS nu Monitoring.

## 2.2.0 (25-12-2026)
- Zoekt op verzoek van het EMS welke apparaten in het netwerk een webpagina hebben, met hun titel. Alleen als apparaten op afstand openen bij de installatie aanstaat. Hij vraagt alleen de startpagina op en logt nergens in.

## 2.1.0 (25-12-2026)
- Bijwerken op afstand kan alleen nog met een versie die door Home of Domotica ondertekend is. De Koppelaar controleert dat zelf, voordat er iets van bewaard of gestart wordt. Ook iemand die het EMS zou overnemen, kan zo geen eigen programma op de Koppelaar zetten.
- Strengere afscherming van het programma op de machine. Die geldt voor nieuwe installaties, en voor een bestaande als je het installatiecommando nog een keer uitvoert.

## 2.0.0 (25-12-2026)
Hoort bij EMS 3.5.0.
- Per apparaat: de Koppelaar houdt bij hoeveel verkeer er met elk apparaat is. Samen met de reactietijd en de gemiste metingen zie je zo of een verbinding goed is, voordat een apparaat echt uitvalt.
- Drukste programma's: welke programma's op deze machine de processor en het geheugen gebruiken, ook buiten de Koppelaar. Alleen de naam gaat naar het EMS, nooit de rest van de opdrachtregel.
- Waar zit een storing: de Koppelaar kijkt elke halve minuut of de router en het internet antwoorden. Na een storing zie je of het aan de router, het internet of het EMS lag. Voor het internet maakt hij alleen even verbinding met 1.1.1.1, 9.9.9.9 of 8.8.8.8 en stuurt niets.
- De machine zelf: drukte per kern, updates van Linux die klaarstaan, of een herstart nodig is, en bij een Raspberry Pi of de voeding sterk genoeg is.
- Nieuwe apparaten in het netwerk: vraagt het EMS erom, dan geeft de Koppelaar bij het zoeken door welke apparaten er in zijn eigen netwerk antwoordden. Dat staat uit tot een beheerder het bij de installatie aanzet.
- Op afstand: de webpagina van een apparaat in huis openen en bedienen vanuit het EMS. Dat staat uit tot een beheerder het bij de installatie aanzet. De Koppelaar bewaakt zelf dat het om een ander apparaat in het eigen netwerk gaat, op een poort voor webpagina's, en hooguit ruim een uur. Wil je het op deze machine helemaal niet, zet dan `"op_afstand": false` in `/etc/hod-koppelaar.json`.

## 1.0.0 (24-12-2026)
- De Koppelaar houdt een open lijn met het EMS. Een opdracht, zoals een stopcontact schakelen of een waarde op de KNX-bus zetten, komt daardoor meteen aan in plaats van bij het volgende bericht. Hiervoor is EMS 3.0.0 nodig.
- Apparaten bedienen: vraagt het EMS erom, dan schakelt de Koppelaar stopcontacten en Shelly's, stelt hij batterijen van HomeWizard in en regelt hij een Peblar-laadpaal. Alleen in het eigen netwerk, en nooit uit zichzelf.
- UniFi: het EMS leest via de Koppelaar een UniFi-console uit, om te zien of netwerkapparaten en camera's aanstaan en of er updates zijn.
- Eerste versie die 1.0 heet. Meten, bewaren en de KNX-verbinding werken zoals in 0.15.

## 0.15 (24-12-2026)
- De naam is nu overal Koppelaar in plaats van EMS-Koppelaar. Verder werkt alles hetzelfde.

## 0.14 (24-12-2026)
- Kopieën van back-ups: de Koppelaar kan de laatste back-ups van het EMS bij zich bewaren. Aan te zetten in het EMS (vanaf 2.7.0) onder Systeem, Back-ups. De kopieën zijn versleuteld; de Koppelaar kan ze zelf niet lezen.
- Overbrengen gaat in stukken naast het meten, en na een onderbreking verder waar het was. Er blijft altijd 500 MB schijfruimte vrij. Een oude kopie gaat pas weg als er genoeg nieuwere zijn.
- `hod-koppelaar status` laat zien hoeveel kopieën er staan en waar.

## 0.13 (24-12-2026)
- Apparaten zoeken: de Koppelaar geeft ook het MAC-adres door van wat hij vindt. Daaraan herkent het EMS (vanaf 2.5.0) ook batterijen en laadpalen die een ander IP-adres hebben gekregen.

## 0.12 (23-12-2026)
- KNX-apparaten controleren: op verzoek van het EMS vraagt de Koppelaar aan apparaten op de bus of ze er nog zijn, één tegelijk. Hij vraagt alleen wat voor apparaat het is, zoals ETS dat ook doet, en schrijft niets.

## 0.11 (23-12-2026)
- Bestanden uit een Gira S1 komen een paar keer zo snel binnen. De rustpauzes uit 0.10 zijn weg: de busverbinding had daar geen last van. Alleen als de KNX-interface echt niet meer antwoordt, wacht het ophalen even.
- Hersteld: "bestand niet compleet" bij het ophalen uit een S1. Bij een trage verbinding met het EMS moest de S1 te lang wachten en brak hij af. De Koppelaar haalt nu op in het tempo van de S1 en bewaart in het geheugen wat het EMS nog niet heeft.

## 0.10 (23-12-2026)
- De busverbinding blijft staan terwijl het EMS logbestanden uit een Gira S1 ophaalt. Zo'n S1 is vaak ook de KNX-interface, en kreeg het te druk. De Koppelaar haalt nu rustiger op en wacht zodra de KNX-interface trager antwoordt. Het ophalen duurt daardoor ongeveer twee keer zo lang.

## 0.9 (23-12-2026)
- Voorbereiding op het ophalen van het KNX-logboek uit een Gira S1: de Koppelaar kan een webpagina of bestand van een apparaat in het netwerk van de klant doorgeven, ook als het groot is. Dat doet hij alleen als het EMS erom vraagt, en alleen voor apparaten in het eigen netwerk.

## 0.8 (23-12-2026)
- KNX-logboek: zet je loggen aan in het EMS, dan geeft de Koppelaar elk telegram op de bus door. Zonder internet bewaart hij ze en stuurt ze later alsnog; de helft van de opslag blijft dan vrij voor de metingen.
- Waarden op de KNX-bus zetten kan alleen als dat in het EMS bij die installatie is aangezet, en alleen op het moment dat iemand erom vraagt.
- Kijkt er in het EMS iemand live mee, dan komen de telegrammen binnen een seconde door.

## 0.7 (23-12-2026)
- Statistieken: de Koppelaar meet elke 10 seconden hoe het met het apparaat gaat (processor, geheugen, temperatuur, schijf, database en netwerk) en stuurt dat mee. Zonder internet gebeurt dat elke minuut en komt het later alsnog binnen.
- Verbindingsgeschiedenis: wanneer de verbinding met het EMS wegviel en terugkwam, met de reden, en wanneer de Koppelaar opnieuw startte.

## 0.6 (23-12-2026)
- KNX: de Koppelaar maakt verbinding met de KNX/IP-interface of -router bij de klant en geeft de waarden van de ingestelde groepsadressen door. Valt het internet weg, dan bewaart hij ook die. Hij vraagt alleen waarden op en kan niets schakelen of schrijven op de bus.
- Apparaten zoeken vindt nu ook KNX/IP-interfaces en -routers.

## 0.5 (23-12-2026)
- Apparaten zoeken: vanuit het beheer zoekt de Koppelaar in het netwerk van de klant naar meters, stopcontacten, batterijen, omvormers en laadpalen die toegevoegd kunnen worden.
- Shelly-apparaten met energiemeting uitlezen, ook als er een wachtwoord op staat.
- Opgelost: vlak na het nasturen van oude metingen kon in zeldzame gevallen een pakketje van een paar tellen vervallen.

## 0.4 (23-12-2026)
- De naam is nu overal Koppelaar.
- Beveiliging: ook op oudere apparaten (Debian 8) wordt nu gecontroleerd of de SolarEdge-cloud echt SolarEdge is.

## 0.3 (23-12-2026)
- Token van een HomeWizard-batterij ophalen via de Koppelaar: de knop Token ophalen werkt nu ook bij klanten met een Koppelaar.

## 0.2 (23-12-2026)
- Bijwerken op afstand vanuit het beheer. Werkt een nieuwe versie niet, dan gaat de Koppelaar vanzelf terug naar de vorige.
- Op afstand herstarten: alleen het programma of de hele Koppelaar.
- Opgelost: zonder ingevulde apparaten meldde de Koppelaar zich na het eerste contact niet meer, en pakte hij nieuwe apparaten niet op.

## 0.1 (23-12-2026)
- Eerste versie: leest de meters bij de klant uit en stuurt de metingen beveiligd naar het EMS.
- Bewaart metingen als het internet wegvalt en stuurt ze daarna op volgorde na, ook na een stroomstoring.
