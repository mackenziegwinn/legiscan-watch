# legiscan-watch

A daily LegiScan bill watcher for Marrick.

- **`scan.py`** searches LegiScan every day (GitHub Actions, about 6:00 am Mountain; 7:00 am during daylight saving time) and saves what is new or changed in `data/`. A GitHub issue opens when something new turns up.
- **`build_page.py`** turns the results into a styled web page, `docs/index.html`, published with GitHub Pages at https://mackenziegwinn.github.io/legiscan-watch/
- **`data/bills_all.json`** is the running list behind the page (every bill seen, newest details, and what changed).
- **`data/report.md`** is the GitHub issue body. On days with new bills it lists **New** and **Changed** bills separately, links to the page, and ends with a short ready-to-send email (counts by concern level plus the page link, no bill details).
- **`page_assets/`** holds the Marrick logo and the Montserrat font (SIL Open Font License). Both are embedded into the page, so it loads nothing from other websites.

The page is sorted by category, then by state (newest last action first within each state). A filter bar lets you narrow by status, state, concern level and date; it opens with no filters applied, and bills from the latest scan are never hidden by the date filter. Category and severity come from simple keyword rules at the top of `build_page.py` (`CATEGORIES`, `EXCLUDE_TERMS`, and the day limits). Edit those lists to tune what shows up. Nothing on the page is reviewed by a person.

The LegiScan API key lives only in the repository secret `LEGISCAN_API_KEY`. Never put it in a file.

Bill data from [LegiScan](https://legiscan.com), licensed CC BY 4.0.
