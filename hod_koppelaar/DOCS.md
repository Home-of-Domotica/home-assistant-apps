# Koppelaar

Leest de energiemeters, laadpalen, batterijen, omvormers en KNX in huis uit en stuurt de metingen naar Monitoring van Home of Domotica. Valt het internet weg, dan bewaart
de Koppelaar de metingen en stuurt hij ze later alsnog.

## Installeren
1. Kies in het beheer van Monitoring bij de installatie **Koppelaar**, **Koppelaar installeren** en dan **Home Assistant**. Je krijgt een installatiecode.
2. Open deze app in Home Assistant, ga naar **Configuratie**, vul de installatiecode in en sla op.
3. Start de app. In het logboek staat binnen een paar tellen "verbonden met Monitoring".

De installatiecode werkt één keer en verdwijnt daarna vanzelf uit het scherm. Welke apparaten uitgelezen worden stel je in Monitoring in, niet hier.

## Bijwerken
Het programma dat meet werkt zich bij vanuit Monitoring; daar hoef je in Home Assistant niets voor te doen. Voor de app eromheen biedt Home Assistant af en toe zelf een nieuwe versie aan.

## Goed om te weten
- De app gebruikt het netwerk van Home Assistant zelf. Dat is nodig voor KNX en om apparaten te vinden. Er gaat geen poort open.
- Het programma draait als gewone gebruiker en kan niet bij Home Assistant.
- De toegang tot Monitoring staat versleuteld in deze app en gaat niet mee in een back-up van Home Assistant. Na het terugzetten van een back-up maak je in Monitoring een nieuwe installatiecode. Metingen die nog onderweg waren zitten ook niet in een back-up.
