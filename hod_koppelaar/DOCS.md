# Koppelaar

Leest de energiemeters, laadpalen, batterijen, omvormers en KNX in huis uit en stuurt de metingen naar Monitoring van Home of Domotica. Valt het internet weg, dan bewaart
de Koppelaar de metingen en stuurt hij ze later alsnog.

## Installeren
1. Kies in het beheer van Monitoring bij de installatie **Koppelaar**, **Koppelaar installeren** en dan **Home Assistant**. Je krijgt een installatiecode.
2. Open deze app in Home Assistant, ga naar **Configuratie** en vul de installatiecode in. Kijk na of het adres van Monitoring klopt. Sla op.
3. Start de app. In het logboek staat binnen een paar tellen "verbonden met Monitoring".

## Configuratie
- **Adres van Monitoring**: waar de metingen naartoe gaan.
- **Installatiecode** of **koppelcode**: alleen nodig om te koppelen. Een gebruikte code verdwijnt hier vanzelf.
- **Pangolin**: alleen als het adres van Monitoring achter een inlogscherm van Pangolin zit.

Welke apparaten uitgelezen worden stel je in Monitoring in, niet hier.

## Bijwerken
Dat gaat vanuit Monitoring, net als bij elke andere Koppelaar. In Home Assistant hoef je niets te doen.

## Goed om te weten
- De app gebruikt het netwerk van Home Assistant zelf. Dat is nodig voor KNX en om apparaten te vinden. Er gaat geen poort open.
- Het programma draait als gewone gebruiker en kan niet bij Home Assistant.
- Een back-up van Home Assistant bevat de koppeling, maar niet de metingen die nog onderweg zijn. Zet zo'n back-up niet terug op een tweede Home Assistant: dan zijn er twee met dezelfde koppelcode.
