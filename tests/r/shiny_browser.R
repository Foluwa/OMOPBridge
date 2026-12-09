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
text_after <- NULL; texts <- list()
if (nzchar(action)) for (a in strsplit(action, " ;; ", fixed = TRUE)[[1]]) {
  if (startsWith(a, "UPLOAD:")) {           # UPLOAD:<css selector>:<file path> -> a file input
    parts <- regmatches(a, regexec("^UPLOAD:(.+?):(/.*)$", a))[[1]]
    root <- b$DOM$getDocument()$root$nodeId
    node <- b$DOM$querySelector(root, parts[2])$nodeId
    b$DOM$setFileInputFiles(files = list(parts[3]), nodeId = node)
  } else js(a)
  Sys.sleep(wait)
  for (i in seq_len(120)) { if (!isTRUE(js("document.documentElement.classList.contains('shiny-busy')"))) break; Sys.sleep(0.25) }
  text_after <- js("document.body.innerText"); texts[[length(texts) + 1L]] <- text_after
}
cat("RESULT", jsonlite::toJSON(list(connected = connected, title = js("document.title"),
    text_before = text_before, text_after = text_after, texts = texts), auto_unbox = TRUE, null = "null"), "\n")
