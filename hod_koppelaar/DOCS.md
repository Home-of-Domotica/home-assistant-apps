# Koppelaar

Leest de energiemeters, laadpalen, batterijen, omvormers en KNX in huis uit en stuurt de metingen naar Monitoring van Home of Domotica. Valt het internet weg, dan bewaart
de Koppelaar de metingen en stuurt hij ze later alsnog.

## Installeren
1. Kies in het beheer van Monitoring bij de installatie **Koppelaar**, **Koppelaar installeren** en dan **Home Assistant**. Je krijgt een installatiecode.
2. Open deze app in Home Assistant, ga naar **Configuratie**, vul de installatiecode in en sla op.
3. Start de app. In het logboek staat binnen een paar tellen "verbonden met Monitoring".

De installatiecode werkt één keer en verdwijnt daarna vanzelf uit het scherm. Welke apparaten uitgelezen worden stel je in Monitoring in, niet hier.

## Het dashboard in Home Assistant
Met **Webinterface openen** op de pagina van deze app zie je het energiedashboard van deze installatie: live, terugkijken en inzicht. Zet **Weergeven in zijbalk** aan om het
altijd bij de hand te hebben, ook in de app van Home Assistant op je telefoon.

Een aparte inlog is niet nodig: wie in Home Assistant is ingelogd kan kijken. Er valt niets te wijzigen. Wat je ziet stelt je installateur in Monitoring in.

**Rechtstreeks in huis:** op `http://<adres van Home Assistant>:8090/` staat hetzelfde dashboard, voor bijvoorbeeld een scherm aan de muur. Daar is geen inlog voor nodig: iedereen op
het netwerk in huis kan het openen. Geef gasten dus een eigen wifi-netwerk, en zet deze poort niet open in de router. Bij **Configuratie** kies je een andere poort; 0 zet het uit.

## Bijwerken
Het programma dat meet werkt zich bij vanuit Monitoring; daar hoef je in Home Assistant niets voor te doen. Voor de app eromheen biedt Home Assistant af en toe zelf een nieuwe versie aan.

## Goed om te weten
- De app gebruikt het netwerk van Home Assistant zelf. Dat is nodig voor KNX en om apparaten te vinden. De enige poort die opengaat is die van het dashboard; zie hierboven.
- Het programma draait als gewone gebruiker en kan niet bij Home Assistant.
- De toegang tot Monitoring staat versleuteld in deze app en gaat niet mee in een back-up van Home Assistant. Na het terugzetten van een back-up maak je in Monitoring een nieuwe installatiecode. Metingen die nog onderweg waren zitten ook niet in een back-up.
