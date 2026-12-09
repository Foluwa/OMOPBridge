# Test helper (not part of the package): drive a running Shiny app in headless Chrome via
# chromote, so tests check the WebSocket connection and reactive behaviour, not only HTTP.
# Usage: Rscript shiny_browser.R URL [JS_ACTION] [WAIT_SECONDS]
# Prints one line: RESULT {"connected":..., "title":..., "text_before":..., "text_after":...}
args <- commandArgs(TRUE); url <- args[1]
action <- if (length(args) > 1 && nzchar(args[2])) args[2] else ""
wait <- if (length(args) > 2) as.numeric(args[3]) else 3
b <- chromote::ChromoteSession$new(width = 1400, height = 1000)
on.exit(try(b$close(), silent = TRUE), add = TRUE)
b$Page$navigate(url); b$Page$loadEventFired(timeout_ = 60)
js <- function(code) b$Runtime$evaluate(code, awaitPromise = TRUE, returnByValue = TRUE)$result$value
connected <- FALSE
for (i in seq_len(240)) {                                     # up to 60 s: Shiny's websocket
  connected <- isTRUE(js("typeof Shiny !== 'undefined' && !!Shiny.shinyapp && Shiny.shinyapp.isConnected()"))
  busy <- isTRUE(js("document.documentElement.classList.contains('shiny-busy')"))
  if (connected && !busy) break
  Sys.sleep(0.25)
}
Sys.sleep(wait)                                              # let initial outputs render
text_before <- js("document.body.innerText")
text_after <- NULL
if (nzchar(action)) {
  js(action); Sys.sleep(wait)
  for (i in seq_len(120)) { if (!isTRUE(js("document.documentElement.classList.contains('shiny-busy')"))) break; Sys.sleep(0.25) }
  text_after <- js("document.body.innerText")
}
cat("RESULT", jsonlite::toJSON(list(connected = connected, title = js("document.title"),
    text_before = text_before, text_after = text_after), auto_unbox = TRUE, null = "null"), "\n")
