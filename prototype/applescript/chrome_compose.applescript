-- argv: url, folder of prepared scripts, number of data scripts, max wait seconds
-- The folder is a private temp folder written by MacHands.gmail_compose. It holds:
--   ready.js     constant: returns "ready" once the compose page has its file input
--   0001.js ...  data: each pushes one base64-only chunk into the page
--   attach.js    constant (gmail_attach.js): attaches, then reports ok/partial/error
-- No user text is ever spliced into a script here.
on run argv
	set u to item 1 of argv
	set dir to item 2 of argv
	set n to (item 3 of argv) as integer
	set waitSecs to (item 4 of argv) as integer
	set readyJs to read (POSIX file (dir & "/ready.js")) as «class utf8»
	set attachJs to read (POSIX file (dir & "/attach.js")) as «class utf8»
	tell application "Google Chrome"
		activate
		if (count of windows) is 0 then make new window
		tell front window
			set t to make new tab with properties {URL:u}
		end tell
		set waited to 0
		repeat while (loading of t) and waited < (waitSecs * 4)
			delay 0.25
			set waited to waited + 1
		end repeat
		set r to ""
		set tries to 0
		repeat while tries < (waitSecs * 2)
			set r to execute t javascript readyJs
			if r is not missing value and r is not "" then exit repeat
			delay 0.5
			set tries to tries + 1
		end repeat
		if r is missing value or r is "" then return "error:compose_not_ready"
		if r is not "ready" then return r
	end tell
	repeat with i from 1 to n
		set nm to text -4 thru -1 of ("0000" & i)
		set js to read (POSIX file (dir & "/" & nm & ".js")) as «class utf8»
		tell application "Google Chrome" to execute t javascript js
	end repeat
	tell application "Google Chrome"
		set r to ""
		set tries to 0
		repeat while tries < (waitSecs * 2)
			set r to execute t javascript attachJs
			if r is not missing value and r is not "" then exit repeat
			delay 0.5
			set tries to tries + 1
		end repeat
		if r is missing value or r is "" then return "error:timeout"
		return r
	end tell
end run
