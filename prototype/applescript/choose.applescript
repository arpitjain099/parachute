-- argv: title, prompt, option 1, option 2, ... Prints the chosen option or nothing.
on run argv
	set ttl to item 1 of argv
	set prm to item 2 of argv
	set opts to items 3 thru -1 of argv
	activate
	set r to choose from list opts with title ttl with prompt prm default items {item 1 of opts}
	if r is false then return ""
	return item 1 of r
end run
