-- The fixture supplies the URL of a newly created, validated local page.
-- Don't assume the front window belongs to this run during a Safari launch.
on run argv
    set expectedURL to item 1 of argv
    if expectedURL does not start with "file:///" then error number -50
    tell application id "com.apple.Safari"
        set previousIDs to (get id of every window)
        make new document with properties {URL:expectedURL}
        repeat 40 times
            delay 0.1
            repeat with candidate in windows
                try
                    set candidateID to id of candidate
                    if candidateID is not in previousIDs and (count of tabs of candidate) is 1 then
                        if (URL of current tab of candidate as text) is expectedURL then
                            activate
                            return candidateID
                        end if
                    end if
                end try
            end repeat
        end repeat
        error number -1728
    end tell
end run
