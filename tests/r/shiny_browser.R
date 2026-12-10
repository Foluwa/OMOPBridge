# Test helper (not part of the package): drive a running Shiny app in headless Chrome via
# chromote, so tests check the WebSocket connection and reactive behaviour, not only HTTP.
# Usage: Rscript shiny_browser.R URL [JS_ACTIONS] [WAIT_SECONDS]
# JS_ACTIONS: one or more JavaScript snippets separated by " ;; ", run in order (each followed
# by WAIT_SECONDS and waiting until Shiny is idle). "UPLOAD:<css selector>:<absolute path>"
# sets a file input's file (as a user would choose it). Prints one line: RESULT {"connected":...,
# "title":..., "text_before":..., "text_after": <after the last action>, "texts": [<after each>]}
args <- commandArgs(TRUE); url <- args[1]
action <- if (length(args) > 1 && nzchar(args[2])) args[2] else ""
wait <- if (length(args) > 2) as.numeric(args[3]) else 3
b <- chromote::ChromoteSession$new(width = 1400, height = 1000)
on.exit(try(b$close(), silent = TRUE), add = TRUE)
# Wait for the page by polling readyState (waiting on loadEventFired after navigate can miss
# an event that has already fired); navigate again once if it has not loaded in 60 s.
loaded <- function() isTRUE(tryCatch(b$Runtime$evaluate("document.readyState === 'complete'",
  returnByValue = TRUE)$result$value, error = function(e) FALSE))
for (attempt in 1:2) {
  b$Page$navigate(url, wait_ = FALSE)
  t0 <- Sys.time()
  while (!loaded() && as.numeric(difftime(Sys.time(), t0, units = "secs")) < 60) Sys.sleep(0.25)
  if (loaded()) break
}
js <- function(code) b$Runtime$evaluate(code, awaitPromise = TRUE, returnByValue = TRUE)$result$value
connected <- FALSE
for (i in seq_len(240)) {                                     # up to 60 s: Shiny's websocket
  connected <- isTRUE(js("typeof Shiny !== 'undefined' && !!Shiny.shinyapp && Shiny.shinyapp.isConnected()"))
  busy <- isTRUE(js("document.documentElement.classList.contains('shiny-busy')"))
  if (connected && !busy) break
  Sys.sleep(0.25)
}
# Wait until Shiny is idle and the page text is unchanged for 2 s (max 90 s): a fixed sleep
# alone is too short on a loaded machine.
settle <- function(limit = 90) {
  last <- NULL; stable <- 0; t0 <- Sys.time()
  while (as.numeric(difftime(Sys.time(), t0, units = "secs")) < limit) {
    busy <- isTRUE(js("document.documentElement.classList.contains('shiny-busy')"))
    now <- js("document.body.innerText")
    if (!busy && identical(now, last)) { stable <- stable + 1; if (stable >= 4) return(invisible()) } else stable <- 0
    last <- now; Sys.sleep(0.5)
  }
}
Sys.sleep(wait)                                              # let initial outputs render
settle()
text_before <- js("document.body.innerText")
text_after <- NULL; texts <- list()
if (nzchar(action)) for (a in strsplit(action, " ;; ", fixed = TRUE)[[1]]) {
  if (startsWith(a, "UPLOAD:")) {           # UPLOAD:<css selector>:<file path> -> a file input
    parts <- regmatches(a, regexec("^UPLOAD:(.+?):(/.*)$", a))[[1]]
    root <- b$DOM$getDocument()$root$nodeId
    node <- b$DOM$querySelector(root, parts[2])$nodeId
    b$DOM$setFileInputFiles(files = list(parts[3]), nodeId = node)
  } else js(a)
  Sys.sleep(wait)
  settle()
  text_after <- js("document.body.innerText"); texts[[length(texts) + 1L]] <- text_after
}
cat("RESULT", jsonlite::toJSON(list(connected = connected, title = js("document.title"),
    text_before = text_before, text_after = text_after, texts = texts), auto_unbox = TRUE, null = "null"), "\n")
