#!/usr/bin/env bash
# Invoke only the fixed host controller, after this repository's SSH identity gate.
# stdout of export-grants is a private pipeline. Do not tee, echo or log it.
set -euo pipefail
umask 077
cd -P "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/_lib_deploy_settings.sh

[[ $# -ge 3 && "$1" == "--confirm" ]] || exit 2
shift
machine="$1"
operation="$2"
shift 2
case "$machine" in space|dev) host="rainier$machine.heiyu.space";; *) exit 2;; esac
app=/root/.config/lzc-egress/bin/egress-host.py
fixed="/usr/bin/python3 -I -B $app"
case "$operation" in
  install|upgrade|undo-upgrade|retire|schedule-on|schedule-off|verify)
    if [[ "$operation" == install || "$operation" == upgrade ]]; then
      [[ $# == 1 && -f "$1" && ! -L "$1" ]] || exit 2
    else
      [[ $# == 0 ]] || exit 2
    fi
    installer="$(base64 < scripts/egress_install.py | tr -d '\n\r')"
    [[ "$installer" =~ ^[[:alnum:]+/=]+$ ]] || exit 2
    cmd="/usr/bin/python3 -I -B -c 'import base64;exec(base64.b64decode(\"$installer\"))' $operation $machine --confirm"
    ;;
  owner)
    [[ $# == 2 && "$1" =~ ^[a-z][a-z0-9._-]{0,95}$ && "$2" =~ ^rel-[a-f0-9]{32}$ ]] || exit 2
    cmd="$fixed owner --owner $1 --maintenance $2 --confirm"
    ;;
  plan|mount|unmount|probe)
    [[ $# == 1 && "$1" =~ ^[a-z][a-z0-9._-]{0,95}$ ]] || exit 2
    cmd="$fixed $operation --target $1 --confirm"
    ;;
  export-grants|dev-key|relay-enable|relay-revoke|discover|run|enroll|status|observe)
    [[ $# == 0 ]] || exit 2
    if [[ "$operation" == export-grants ]]; then
      [[ -p /dev/stdout ]] || { echo 'Use a private pipe to the grant importer.' >&2; exit 2; }
    fi
    if [[ "$operation" == observe ]]; then
      cmd="$fixed run --observe --confirm"
    else
      cmd="$fixed $operation --confirm"
    fi
    ;;
  *) exit 2;;
esac

mihomo_require_apply_confirmation "$host" root 1 "$operation"
function invoke_egress_controller() {
  ssh -T -a -x -oControlMaster=no -oControlPath=none -oBatchMode=yes -oIdentitiesOnly=yes \
    -oStrictHostKeyChecking=yes -oGlobalKnownHostsFile=/dev/null -oClearAllForwardings=yes \
    -oUserKnownHostsFile="$MIHOMO_KNOWN_HOSTS_FILE" -oHostKeyAlgorithms=ssh-ed25519 \
    -oUpdateHostKeys=no -oConnectTimeout=10 "root@$host" "$cmd"
}
case "$operation" in
  install|upgrade)
    python3 -I -B scripts/egress_install.py build "$1" | invoke_egress_controller;;
  dev-key)
    [[ "$machine" == dev && ! -t 0 ]] || exit 2
    python3 -I -B -c 'import json,sys
v=json.loads(sys.stdin.buffer.read(1024))
if set(v) != {"publicKey","fingerprint"} or v["fingerprint"] != sys.argv[1]: sys.exit(2)
print(json.dumps(v))' "$(mihomo_checked_in_fingerprint rainierspace.heiyu.space)" | invoke_egress_controller;;
  relay-enable)
    [[ ! -t 0 ]] || exit 2
    invoke_egress_controller;;
  *) invoke_egress_controller </dev/null;;
esac
