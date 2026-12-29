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

* Market data comes from [Ardent Insight](https://ardent-insight.com) or [Spansh](https://spansh.co.uk). Choose which one is asked first next to _Find Markets_. If it does not work, the other one is used. After each search, the text next to the _Progress_ and _Markets_ tabs and the list of messages show where the data came from. The search system and commodity names are sent to them. The data is reported by players, so stock can be out of date.
* The last good search results are saved in 'configs/market_cache.json'. If both services are down, they are used as long as they are not older than 'Max age of market data'. The real stock is checked after docking.
* If the site's system is too new to be known, enter a nearby populated system in 'Search near system'.
* Only orbital stations are used, and Fleet Carriers are ignored. _Planetary ports (experimental)_ also uses ports on planets. This is a prototype: only use it while you are watching, and be ready to take over. CMM Composite and Ceramic Composites are only made on planets, so without it the run cannot get them: 'Progress' marks them "planetary ports only" and counts the loads and time left without them.
* Markets within one jump of the site are used first, as these trips are the fastest. This is how far the ship can jump with a full hold and a full tank. Only if none of them has what is needed, markets up to 'Max distance' are used. To never make more than one jump, set it to your loaded jump range.
* Tick _Avoid Dodecs_ to use them only if the other markets need more than one jump.
* 'Find Markets' also suggests stations within one jump whose market data is older than 'Max age of market data', up to a year, if they may have at least half a load. With _Avoid Dodecs_ no Dodecs are suggested for a check. Planetary ports are only suggested with _Planetary ports_.
* If such stations have goods that the stations with newer data within one jump do not have (Dodecs do not count with _Avoid Dodecs_), EDAP asks at the start of Construction Assist if it may check them in this run. With 'Yes' it flies there first, before it uses any other market, and buys the goods if they are there. Cargo on board that the site needs is delivered before the check. Less than a tenth of the hold is taken along instead.
* If the ship is already docked at a station that sells something the site needs, EDAP always buys there first. No answer within 30 seconds means 'No'. What was really for sale is saved and counts as new market data. Up to five checks may fail in a run.
* The game's docking computer sometimes hits Dodec stations. The ship is repaired after docking, but it could be lost. Tick _Dock at Dodecs by hand_ to avoid this. EDAP then flies to the station, waits until you have docked and continues with buying. Do not tick it for unattended runs.
* The name of the selected commodity is checked on screen before it is bought, so market filters may stay on if they show the needed goods.
* If a purchase does not arrive in the hold, it is tried up to three times. A picture of each failed try is saved in 'debug-output/images'.
* The assist stops if a delivery does not go through, the wrong item is bought, or three markets cannot be used.
