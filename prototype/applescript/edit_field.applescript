-- argv: title, prompt, current value, timeout seconds. Prints "ok" + newline + text, or "cancel".
on run argv
	set ttl to item 1 of argv
	set prm to item 2 of argv
	set cur to item 3 of argv
	set secs to (item 4 of argv) as integer
	activate
	try
		set r to display dialog prm with title ttl default answer cur buttons {"Cancel", "OK"} default button "OK" cancel button "Cancel" giving up after secs
	on error number -128
		return "cancel"
	end try
	if gave up of r then return "cancel"
	return "ok" & linefeed & (text returned of r)
end run
