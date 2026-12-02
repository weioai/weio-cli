"""Render shell completions from the active CLI parser."""

import argparse
from shlex import quote


def _inventory(parser):
    routes = {}
    transitions = {}
    value_options = set()

    def visit(node, route):
        words = []
        options = {}
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    words.append(name)
                    child_route = f"{route}/{name}"
                    transitions[f"{route}:{name}"] = child_route
                    visit(child, child_route)
            elif action.option_strings:
                takes_value = action.nargs != 0
                for flag in action.option_strings:
                    if action.help != argparse.SUPPRESS:
                        options[flag] = takes_value
                    if takes_value:
                        value_options.add(flag)
            elif action.choices:
                words.extend(str(choice) for choice in action.choices)
        routes[route] = (words, options)

    visit(parser, "root")
    return routes, transitions, sorted(value_options)


def _posix_candidates(routes, transitions, value_options):
    consuming = "|".join(map(quote, value_options))
    lines = [
        "_weio_candidates() {",
        "  local route=root pending=no word",
        '  for word in "$@"; do',
        '    if [ "$pending" = yes ]; then pending=no; continue; fi',
        '    case "$word" in',
        "      --) return 0 ;;",
        "      --*=*) ;;",
        f"      {consuming}) pending=yes ;;",
        "      -*) ;;",
        '      *) case "$route:$word" in',
    ]
    lines.extend(f"           {quote(token)}) route={quote(route)} ;;"
                 for token, route in transitions.items())
    lines.extend([
        "         esac ;;",
        "    esac",
        "  done",
        '  [ "$pending" = no ] || return 0',
        '  case "$route" in',
    ])
    lines.extend(f"    {quote(route)}) printf '%s\\n' {quote(' '.join([*words, *options]))} ;;"
                 for route, (words, options) in routes.items())
    return "\n".join([*lines, "  esac", "}", ""])


def _fish(routes, transitions, value_options):
    lines = [
        "function _weio_at",
        "    set -l tokens (commandline -opc)",
        "    set -e tokens[1]",
        "    set -l route root",
        "    set -l pending 0",
        "    for word in $tokens",
        "        if test $pending -eq 1",
        "            set pending 0",
        "            continue",
        "        end",
        "        switch $word",
        "            case --",
        "                return 1",
        "            case '--*=*'",
        "                continue",
        "            case " + " ".join(map(quote, value_options)),
        "                set pending 1",
        "            case '-*'",
        "                continue",
        "            case '*'",
        '                switch "$route:$word"',
    ]
    for token, route in transitions.items():
        lines.extend([f"                    case {quote(token)}", f"                        set route {quote(route)}"])
    lines.extend([
        "                end",
        "        end",
        "    end",
        '    test "$pending" -eq 0; and test "$route" = "$argv[1]"',
        "end",
    ])
    for route, (words, options) in routes.items():
        prefix = f"complete -c weio -n {quote('_weio_at ' + route)}"
        if words:
            lines.append(f"{prefix} -f -a {quote(' '.join(words))}")
        for flag, takes_value in options.items():
            option = "-l" if flag.startswith("--") else "-s"
            required = " -r" if takes_value else ""
            lines.append(f"{prefix} {option} {quote(flag.lstrip('-'))}{required}")
    return "\n".join([*lines, ""])


def render_completion(parser, shell):
    routes, transitions, value_options = _inventory(parser)
    if shell == "fish":
        return _fish(routes, transitions, value_options)
    candidates = _posix_candidates(routes, transitions, value_options)
    if shell == "bash":
        return candidates + '''\
_weio_complete() {
  local candidates
  candidates=$(_weio_candidates "${COMP_WORDS[@]:1:COMP_CWORD-1}")
  COMPREPLY=( $(compgen -W "$candidates" -- "${COMP_WORDS[COMP_CWORD]}") )
}
complete -F _weio_complete weio
'''
    return "#compdef weio\n" + candidates + '''\
_weio_complete() {
  local candidates
  candidates=$(_weio_candidates "${words[@]:1:$((CURRENT - 2))}")
  local -a matches
  matches=( ${=candidates} )
  compadd -- "${matches[@]}"
}
compdef _weio_complete weio
'''
