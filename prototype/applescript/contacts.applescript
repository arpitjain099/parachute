-- argv: name query. Prints one line per person: name TAB emails TAB phones TAB nickname
on run argv
	set q to item 1 of argv
	set out to {}
	tell application "Contacts"
		set ps to (every person whose name contains q or nickname contains q)
		set n to 0
		repeat with p in ps
			set n to n + 1
			if n > 10 then exit repeat
			set AppleScript's text item delimiters to ","
			set em to (value of every email of p) as text
			set ph to (value of every phone of p) as text
			set nn to nickname of p
			if nn is missing value then set nn to ""
			set end of out to (name of p) & tab & em & tab & ph & tab & nn
		end repeat
	end tell
	set AppleScript's text item delimiters to linefeed
	return out as text
end run
