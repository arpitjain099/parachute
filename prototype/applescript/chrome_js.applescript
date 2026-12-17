-- argv: url, javascript (a constant file shipped with the app, never user text), max wait seconds
-- Opens the URL in a new Chrome tab, waits for it to load, then polls the
-- script until it returns a non-empty string.
on run argv
	set u to item 1 of argv
	set js to item 2 of argv
	set waitSecs to (item 3 of argv) as integer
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
			set r to execute t javascript js
			if r is not missing value and r is not "" then exit repeat
			delay 0.5
			set tries to tries + 1
		end repeat
		if r is missing value then return ""
		return r
	end tell
end run
