# Colonization (Construction Projects) Editor
Aids with colonization construction projects, determining what commodities are needed for each project. 
Colonization editor allows you to edit your colonization projects.

Use the 'Load Construction Commodities' button on the 'Waypoints > Global Shopping List' tab to add the commodities selected to be included in the Global Shopping List. This will replace the current Global Shopping List.

## Colonization Editor

![Colonization Editor](../screen/ColonizationEditor.png)

### Main buttons

* Open - Loads the construction data
* Save - Saves the construction data. The only data that can be saved is the 'Include' check state.

### Constructions List

![Colonization Editor - Constructions List](../screen/ColonizationEditorConstructionsList.png)

The list...

* Del - Removes the selected construction project. Note that visiting the construction site (if it exists) will add the construction site again, so use the 'Include' check option to exclude the counting of commodities for ongoing constructions. 

### Commodities List

![Colonization Editor - Commodities List](../screen/ColonizationEditorCommoditiesList.png)

The list will include the commodities for all 'included' construction projects.

## Construction Assist

Hauls commodities to an orbital construction site until it has everything it needs. It finds a market, fills the hold, delivers, checks what is still needed and repeats.

### Before starting

* Dock at the construction site once, so that EDAP records what it needs.
* The ship needs an Advanced Docking Computer and cargo space.
* Turn off 'Automatic logout'.
* If the site cannot be selected by name in the Nav Panel, bookmark it in the Galaxy Map and enter the bookmark type and number.

### Use

* Click 'Open' and select the construction site. This is not needed if there is only one unfinished site.
* Click 'Find Markets' to preview the markets, best first.
* Tick 'Construction Assist' to start. Untick it, or use the Stop All hotkey, to stop.
* The 'Progress' view shows the current step and how long it has taken, the trip, the hold, what the site still needs, the time left at the pace of this run, and a list of recent messages.
* 'Save All Settings' keeps the settings.

### Notes

* Market data comes from the [Ardent Insight](https://ardent-insight.com) API. The search system and commodity names are sent to it. The data is reported by players, so stock can be out of date.
* If the site's system is too new to be known, enter a nearby populated system in 'Search near system'.
* Only orbital stations are used, and Fleet Carriers are ignored. _Planetary ports (experimental)_ also uses ports on planets. This is a prototype: only use it while you are watching, and be ready to take over.
* The game's docking computer sometimes hits Dodec stations. The ship is repaired after docking, but it could be lost. Tick _I dock at Dodec stations by hand_ to avoid this. EDAP then flies to the station, waits until you have docked and continues with buying. Do not tick it for unattended runs.
* The name of the selected commodity is checked on screen before it is bought, so market filters may stay on if they show the needed goods.
* If a purchase does not arrive in the hold, it is tried up to three times. A picture of each failed try is saved in 'debug-output/images'.
* The assist stops if a delivery does not go through, the wrong item is bought, or three markets cannot be used.
