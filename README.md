# legiscan-watch

A daily LegiScan bill watcher for Marrick.

- **`scan.py`** searches LegiScan every day (GitHub Actions, 3:30 pm Mountain) and saves what is new or changed in `data/`. A GitHub issue opens when something new turns up.
- **`build_page.py`** turns the results into a styled web page, `docs/index.html`, published with GitHub Pages at https://mackenziegwinn.github.io/legiscan-watch/
- **`data/bills_all.json`** is the running list behind the page (every bill seen, newest details).

The page is sorted by category, then by state. Category and severity come from simple keyword rules at the top of `build_page.py` (`CATEGORIES`, `EXCLUDE_TERMS`, and the day limits). Edit those lists to tune what shows up. Nothing on the page is reviewed by a person.

The LegiScan API key lives only in the repository secret `LEGISCAN_API_KEY`. Never put it in a file.

Bill data from [LegiScan](https://legiscan.com), licensed CC BY 4.0.
