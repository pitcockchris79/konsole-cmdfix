# cmdfix: Fish integration (`cmdfix init fish | source`)

set -q CMDFIX_BIN; or set -gx CMDFIX_BIN cmdfix
set -q CMDFIX_ENABLED; or set -gx CMDFIX_ENABLED 1
set -q CMDFIX_SHOW_REASON; or set -gx CMDFIX_SHOW_REASON 1

set -g _CMDFIX_LAST_FAILED_CMD ""
set -g _CMDFIX_LAST_FAILED_EXIT 0
set -g _CMDFIX_SUGGESTION ""

function _cmdfix_fish_postexec --on-event fish_postexec
    set -l code $status
    set -l raw "$argv[1]"
    test "$CMDFIX_ENABLED" = "1"; or return
    test -n "$raw"; or return
    test $code -ne 0; or return
    contains -- $code 130 141 148; and return

    set -l base (string split ' ' -- $raw)[1]
    contains -- $base vim nvim vi nano less more man top htop ssh tmux screen fix cmdfix cmdfix-toggle; and return
    if test $code -eq 1; and contains -- $base grep rg diff test '['
        return
    end

    set -g _CMDFIX_LAST_FAILED_CMD "$raw"
    set -g _CMDFIX_LAST_FAILED_EXIT $code
    set -g _CMDFIX_SUGGESTION ""

    set -l out ($CMDFIX_BIN --cmd "$raw" --exit $code --cwd "$PWD" --json 2>/dev/null)
    if test -n "$out"
        set -l fixed (printf '%s' "$out" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("command",""))' 2>/dev/null)
        set -l reason (printf '%s' "$out" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("reason",""))' 2>/dev/null)
        if test -n "$fixed"
            set -g _CMDFIX_SUGGESTION "$fixed"
            set_color brblack
            echo "  cmdfix: $fixed   [Ctrl+G to load]"
            if test "$CMDFIX_SHOW_REASON" = "1"; and test -n "$reason"
                echo "          ($reason)"
            end
            set_color normal
        end
    end
end

function _cmdfix_fish_accept
    if test -n "$_CMDFIX_SUGGESTION"
        commandline -r "$_CMDFIX_SUGGESTION"
        set -g _CMDFIX_SUGGESTION ""
        commandline -f repaint
        return
    end
    if test -n "$_CMDFIX_LAST_FAILED_CMD"
        set -l fixed ($CMDFIX_BIN --cmd "$_CMDFIX_LAST_FAILED_CMD" --exit $_CMDFIX_LAST_FAILED_EXIT --cwd "$PWD" 2>/dev/null)
        if test -n "$fixed"
            commandline -r "$fixed"
            commandline -f repaint
        end
    end
end

function fix
    if test (count $argv) -eq 0
        if test -n "$_CMDFIX_SUGGESTION"
            commandline -r "$_CMDFIX_SUGGESTION"
        else if test -n "$_CMDFIX_LAST_FAILED_CMD"
            set -l fixed ($CMDFIX_BIN --cmd "$_CMDFIX_LAST_FAILED_CMD" --exit $_CMDFIX_LAST_FAILED_EXIT --cwd "$PWD")
            test -n "$fixed"; and commandline -r "$fixed"
        else
            echo "cmdfix: no previous failed command" >&2
            return 1
        end
    else
        set -l fixed ($CMDFIX_BIN --ask "$argv" --cwd "$PWD")
        test -n "$fixed"; and commandline -r "$fixed"
    end
end

function cmdfix-toggle
    if test "$CMDFIX_ENABLED" = "1"
        set -gx CMDFIX_ENABLED 0
        echo "cmdfix: auto-suggest paused for this tab"
    else
        set -gx CMDFIX_ENABLED 1
        echo "cmdfix: auto-suggest enabled"
    end
end

bind \cg _cmdfix_fish_accept
