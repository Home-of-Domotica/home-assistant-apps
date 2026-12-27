# Wijzigingen

De Koppelaar voor Home Assistant heeft eigen versienummers, los van die voor Linux. Nieuwste versie bovenaan. Bijwerken gaat vanuit Monitoring.

## 1.3.0 (27-12-2026)
Programma 2.7.0.
- Leest thuiscentrales van E3/DC en Hager ook uit via RSCP, hun eigen versleutelde protocol. Er wordt alleen gelezen. Bijwerken met de knop in Monitoring is genoeg.

## 1.2.1 (27-12-2026)
Programma 2.6.1.
- Beveiligde verbindingen met apparaten gebruiken de schrijfwijze van nu, zodat de app ook met een volgende versie van Python blijft werken. Verder verandert er niets; bijwerken met de knop in Monitoring is genoeg.

## 1.2.0 (27-12-2026)
Programma 2.6.0.
- Webinterface: open het energiedashboard van deze installatie met **Webinterface openen**, of zet het in de zijbalk. Inloggen bij Monitoring hoeft niet: wie in Home Assistant is ingelogd kan kijken. Het is alleen kijken, en je ziet wat in Monitoring voor de klant zichtbaar is.
- Dashboard in huis: hetzelfde dashboard is ook rechtstreeks te openen op `http://<adres van Home Assistant>:8090/`, bijvoorbeeld voor een scherm aan de muur. Dat kan zonder inlog en alleen in het eigen netwerk. De poort stel je in bij Configuratie; 0 zet het uit.
- Dit onderdeel zit in de app zelf. Werk de app daarom één keer bij in Home Assistant; met de knop in Monitoring komt deze pagina er niet bij.
- Zoeken: het interne netwerk van Home Assistant wordt overgeslagen.
- Logboek: geen herhaalde melding meer over een oudere schrijfwijze.

## 1.1.1 (27-12-2026)
Programma 2.5.1.
- Omvormers van Trannergy en Omnik: vraagt de actuele waarden rustiger, wacht langer op het antwoord en kan ook een nieuwere soort module vragen. Er wordt alleen gelezen.

## 1.1.0 (27-12-2026)
Programma 2.5.0.
- Zonnepanelen: leest ook omvormers van Trannergy en Omnik uit, via hun wifi- of netwerkmodule. Er wordt alleen gelezen.

## 1.0.0 (27-12-2026)
Programma 2.4.0.
- Eerste versie: de Koppelaar als app in Home Assistant, met alles wat hij op Linux ook doet. Hieronder staat wat erin zit.
- Koppelen: één installatiecode uit Monitoring is genoeg. Het adres en de toegang zitten daarin. Na het koppelen verdwijnt de code uit het scherm.
- Meters: leest HomeWizard uit (P1-meter, kWh-meters, watermeter, stopcontacten en batterijen) en Shelly met energiemeting, ook als er een wachtwoord op staat.
- Zonnepanelen: leest SolarEdge-omvormers via Modbus, met status, spanning, vermogensgrens en, waar aanwezig, reeksen panelen, een SolarEdge-meter en een batterij. Er wordt alleen gelezen.
- Batterijen en laadpalen: leest een Sessy-thuisbatterij en een Peblar-laadpaal uit.
- KNX: maakt verbinding met een KNX/IP-interface of -router en geeft de waarden van groepsadressen door.
- KNX-logboek: geeft elk telegram op de bus door, live mee te kijken in Monitoring. Zonder internet bewaart hij ze en stuurt ze later na.
- KNX-apparaten controleren: vraagt op verzoek aan apparaten op de bus of ze er nog zijn. Daarbij wordt niets geschreven.
- Gira S1: haalt het KNX-logboek van zijn geheugenkaart op en houdt de firmware van Gira-apparaten in de gaten.
- UniFi: geeft door of netwerkapparaten, camera's en deuren online zijn, of er updates zijn en hoe het met de schijven van de console gaat.
- Bedienen: schakelt stopcontacten en Shelly's, stelt batterijen van HomeWizard in, regelt een Peblar-laadpaal en zet waarden op de KNX-bus. Alleen als Monitoring erom vraagt, en nooit uit zichzelf.
- Zoeken: vindt meters, stopcontacten, batterijen, omvormers, laadpalen, KNX-interfaces en UniFi-consoles in het netwerk, ook in andere VLAN's. Krijgt een apparaat een ander adres, dan gaat het vanzelf mee.
- Nieuwe apparaten in het netwerk: meldt wat er nieuw bij komt. Staat uit tot een beheerder het aanzet.
- Op afstand: de webpagina van een apparaat in huis openen vanuit Monitoring. Staat uit tot een beheerder het aanzet, en stopt na ruim een uur.
- Internet weg: metingen en KNX-telegrammen worden bewaard, tot 500 MB, en later op volgorde nagestuurd. Ook na een stroomstoring.
- Meer Koppelaars: verdeelt het werk met een Koppelaar op Linux of in een Gira X1, en neemt het over als een andere uitvalt.
- Verbinding: per apparaat de reactietijd, het verkeer en gemiste metingen. Na een storing is te zien of het aan de router, het internet of Monitoring lag.
- Statistieken: processor, geheugen, schijf en netwerk van de computer waar Home Assistant op draait.
- Kopieën van back-ups: kan versleutelde back-ups van Monitoring bij zich bewaren. Er blijft altijd ruimte vrij voor Home Assistant.
- Bijwerken: vanuit Monitoring, ook op afstand. Alleen een versie die door Home of Domotica ondertekend is wordt aangenomen. Werkt een nieuwe versie niet, dan komt de vorige vanzelf terug.
- Ander adres: krijgt Monitoring een nieuw adres, dan is de Koppelaar met één knop over te zetten.
- Beveiliging: de toegang tot Monitoring staat versleuteld in de app en gaat niet mee in een back-up van Home Assistant. Het programma draait als gewone gebruiker, kan niet bij Home Assistant en zet geen poort open.
