on run argv
	set a to item 1 of argv
	tell application "Spotify"
		if a is "play" then
			play
		else if a is "pause" then
			pause
		else if a is "toggle" then
			playpause
		else if a is "next" then
			next track
		else if a is "previous" then
			previous track
		end if
	end tell
	return "Spotify"
end run
