#!/usr/bin/env bash
# Checks every hour of INTEVIA's public stamps with openssl. Run:  bash verify.sh   (in a copy of this repository)
#
# There are two ways through the record. The quick one reads ordinary hour paths in batches and uses the shared
# list and status rules, checking bytes and line counts as well. An hour without a complete, matching stream row
# goes through the separate checks, with their full diagnostics. For a long queue, four readers check receipts;
# a missing or incomplete reply from a reader is checked individually. Only the parent writes the report, in order.
#
# One line an hour, then what the whole history shows and does not show. It ends in one of four ways:
#   0  every hour has a list that follows the one before it, and a receipt that holds from a service that INTEVIA names;
#      the newest list is not late, the last reading of the whole record is not overdue, and this copy's history was read
#   3  nothing wrong was found, but not everything is proved: what is not is named. One hour that is late comes here, and
#      so does a copy whose history was not read
#   1  something is wrong, or the stamp has stopped, or no list of the last three hours has both a reported success
#      and a reply that holds (including a demo or a reply whose certificate day cannot be shown)
#   2  nothing was checked: this computer lacks a tool, the line ends of this file were changed, or the requested folder could
#      not be entered. It says nothing of the record
#
# What an hour can be, and what is said of it. FAULT means that the check ends with 1. Every fault is named again at the end.
#   its list            follows | opening | follows after N missing hours (counted) | DOES NOT FOLLOW (fault)
#                       NO LIST, or a list or a time that cannot be read (fault; the check goes on to the next hour)
#                       a chain named twice, or not as many chains as the list says (fault)
#                       a chain gone, shorter or rewritten since the list before (fault)
#   its receipts        signed, with the service's name and time | DEMO, not proof | NO RECEIPT (counted)
#                       from a service that services.txt does not name, or names for a later day: no proof (counted)
#                       signed on a day that cannot be shown to lie within its certificate's life: no proof (counted)
#                       fails its check, or signed at another time than its list says, or not the named certificate (fault)
#                       RECEIPT GONE: the hour's own status says that there was one (fault)
#   its status line     a mismatch, now or remembered by a later hour (fault) | incomplete | none, or another hour's (fault)
#   its whole reading   none due | found unchanged | begun, no result | failed | a mismatch (fault) | its result gone (fault)
#   its files           a name that no file here may have (fault); a link or a special record file is refused before it is read
#                       deleted, changed or added after they were published (fault), where this copy holds the history, except
#                       for a whole.txt that is first added while its hour is still among the last two lists
# And of the whole history:
#   the newest hour     one hour late (counted) | two whole hours with no list: stopped (ends with 1)
#                       no receipt, or not from every service (counted) | no service in three hours (ends with 1)
#                       a service that INTEVIA's own run calls silent (counted; the watch, when running, can tell INTEVIA Support)
#                       later than this computer's clock (counted)
#   the whole record    last read more than 48 hours before the newest list, or never (counted)
#   the history         one that begins with lists already in it, so that all of it could have been written in one go (counted)
#                       not read: a ZIP, a shallow clone, no git, a partial copy without the needed objects, or a git that
#                       refuses or fails (counted); the check does not fetch missing objects
#                       files that lie here and that it does not hold (counted)
#   .gitattributes      missing, or without its line (counted): a clone on Windows may then be no true copy
#   the services        a current line of any other form, a valid line changed or taken out, or a service named after its day (fault)
#                       a historical line of another form is said too, but names no service and no receipt rests on it
# What it can never know: whether a list was true when it was made, when an unsigned list was written, whether a
# certificate here is really the service's own, and whether this history was made hour by hour: whoever writes commits
# chooses their dates. The last lines say what to compare, and with what.
# The line ends are counted with tr, because the grep of Git for Windows drops them while it reads and finds none.
# The next line ends with a remark, so that it is still read where every line end was changed. Nothing after it would be.
if [ "$(cat "${BASH_SOURCE[0]}" | LC_ALL=C tr -cd '\r' | wc -c | tr -d ' ')" -gt 0 ]; then echo "NOT CHECKED. The line ends of this file were changed when it was copied, as Git for Windows does where a repository has no .gitattributes. Nothing was checked, and this says nothing of INTEVIA's record. Make a new clone with:  git clone -c core.autocrlf=false  and the repository's address. Then tell INTEVIA Support, support@openintevia.org, that .gitattributes may be missing."; exit 2; fi #
set -u
export LC_ALL=C
# Check this copy even when called from a shell opened by another Git operation.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
# Read the copy already here: Git must not repair a partial clone by fetching objects, or refresh its index.
# The empty transport allowlist also guards Git versions without the no-lazy-fetch switch.
export GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL="" GIT_OPTIONAL_LOCKS=0
cd "${1:-$(dirname "$0")}" || exit 2
secs() { date -u -d "$1" +%s 2>/dev/null || date -u -j -f %Y-%m-%dT%H:%M:%SZ "$1" +%s 2>/dev/null; }
# openssl's "Jan 12 10:03:11 2027 GMT", as seconds. Any part of a second is left out.
signed() { local t; t=$(echo "$1" | sed 's/\(:[0-9][0-9]\)\.[0-9]*/\1/'); date -u -d "$t" +%s 2>/dev/null || date -u -j -f "%b %e %T %Y GMT" "$t" +%s 2>/dev/null; }
sum() { openssl dgst -sha256 -r "$1" 2>/dev/null | cut -c1-64; }
number() { case "$1" in '' | *[!0-9]*) return 1 ;; esac; }

# What this check needs. Without one of these, a sound record would look like a false one. Windows has a find and a sort of its own,
# which do other things: so those that could be another program are tried, and not only looked for.
lacks=""
lack() { case "$lacks " in *" $1 "*) ;; *) lacks="$lacks $1" ;; esac; }
for tool in awk basename cat comm cut find grep head ls paste sed sort tail tr wc date openssl; do command -v "$tool" >/dev/null 2>&1 || lack "$tool"; done
[ "$(find . -maxdepth 0 -type d 2>/dev/null)" = . ] || lack find
[ "$(printf 'b\na\nb\n' | sort -u 2>/dev/null)" = $'a\nb' ] || lack sort
[ "$(secs 2027-01-12T10:00:00Z)" = 1799748000 ] || lack date
[ "$(echo x | openssl dgst -sha256 -r 2>/dev/null | cut -c1-64)" = 73cb3858a687a8494ca3323053016282f3dad39d42cf62ca4e79dda2aac7d9ac ] || lack openssl
openssl ts -help 2>&1 | grep -q -e -verify || lack openssl
if [ -n "$lacks" ]; then
  echo "NOT CHECKED. This computer lacks a tool that the check needs, or has another program under its name:$lacks. Nothing was checked, and this says nothing of INTEVIA's record. On Windows, run it in Git Bash, which comes with Git for Windows and brings them all."
  exit 2
fi

one_line() { awk 'NR!=1 || /[^ -~]/ {bad=1} END {exit (bad || NR!=1)}' "$1" 2>/dev/null && [ "$(tail -c 1 "$1" | wc -l)" -eq 1 ]; }
first() { head -n 1 "$1" 2>/dev/null | tr -cd '[:print:]'; }
one_of() { if [ "$1" = 1 ]; then echo "1 $2"; else echo "$1 $3"; fi; }
# A receipt is signed just after its list is made: at most an hour after, or five minutes before for clocks that differ.
LATE=3600 EARLY=300
# A list is due each hour. Two hours after the newest one's hour began, one whole hour has gone by and left no list: a run can
# be slow, and that is no alarm. After three, two whole hours have: the stamp has stopped. INTEVIA Support is told by the same
# rule (HOURS_BACK in core/stamp_watch.py).
LIST_LATE=7200 LIST_STOPPED=10800
# The whole record is read once in 24 hours. After 48, two readings in a row have failed or were missed. INTEVIA Support is told then too.
WHOLE_LATE=172800
faults=0 hours=0 proved=0 unsigned=0 missing=0 last=incomplete newest="" newest_at="" whole=never whole_at="" first_list="" first_hour="" wrongs="" notes="" why="" at_fault=0 demos=0 begun=0 outside=0
clock=$(date -u +%s) recent=0 answered=0 absent="" silent="" newest_good=0
before="" before_period="" before_at="" run=0 from="" to=""

fault() {
  local reason=$1
  reason=${reason#"${reason%%[! ,]*}"}
  reason=${reason%"${reason##*[! ]}"}
  line="$line$1" bad=1 because="$because; $reason"
}  # Something wrong in this hour: said in its line, and again at the end.
blame() { at_fault=$((at_fault + 1)); if [ "$at_fault" -le 20 ]; then why="$why
  $1"; fi; }
ask="Ask INTEVIA Support, support@openintevia.org, and send these last lines. LAPSES.md says what INTEVIA knows of each hour that went wrong."
stop_faults() {
  echo "What is wrong:$why"
  if [ "$at_fault" -gt 20 ]; then echo "  and $((at_fault - 20)) more, in capitals above."; fi
  echo "RESULT: SOMETHING IS WRONG. Until it is explained, do not rely on the hours named here. Keep this copy: it shows what stood here today."
  echo "$ask"; exit 1
}

# A service's name has one form: small letters and numbers, in parts joined by single hyphens. Every published file has one of
# the names below, so that none can pass for something that it is not. What a computer itself puts into a folder is passed over.
NAME='[a-z0-9]{1,20}(-[a-z0-9]{1,20}){0,3}'
HOUR_FILE="(manifest\.txt|request\.tsq|status\.txt|whole\.txt|$NAME\.(tsr|rejected))"
# Do not open a link or a special file just to report that it has no place here.
# This also covers linked directories and the two top-level record files we read below.
not_plain=$(find stamps certs late ! -type d ! -type f 2>/dev/null
  for path in services.txt .gitattributes; do
    if [ -L "$path" ] || { [ -e "$path" ] && [ ! -f "$path" ]; }; then printf '%s\n' "$path"; fi
  done)
if [ -n "$not_plain" ]; then
  blame "FILES THAT HAVE NO PLACE HERE, by their name or their kind. No receipt among them is counted:$(echo "$not_plain" | tr -cd '[:print:]\n' | head -n 20 | sed 's/^/\
    /')"
  stop_faults
fi
odd=$(find stamps certs late ! -type d 2>/dev/null | grep -avE '/(\.DS_Store|Thumbs\.db|desktop\.ini)$' |
  grep -avE "^(stamps/[0-9]{4}/[0-9]{2}/[0-9]{2}/[0-9]{2}/$HOUR_FILE|late/[0-9]{4}/[0-9]{2}/[0-9]{2}/[0-9]{2}/[0-9]+/($HOUR_FILE|why\.txt)|certs/$NAME\.pem)$" | sort -u)
if [ -n "$odd" ]; then
  faults=$((faults + 1)); blame "FILES THAT HAVE NO PLACE HERE, by their name or their kind. No receipt among them is counted:$(echo "$odd" | tr -cd '[:print:]\n' | head -n 20 | sed 's/^/\
    /')"
fi

# The services that INTEVIA names. services.txt holds remarks (# and a space), empty lines, and lines of one form, one space between
# the parts: name, the hour from which it counts, the SHA-256 of its file in certs/, its page. Anything else is a fault.
SERVICE="^$NAME [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z [0-9a-f]{64} https://[!-~]+$"
services=0 s_name=() s_day=() s_since=() s_right=() said_services=""
place_of() { local i=0; at_place=-1; while [ "$i" -lt "$services" ]; do if [ "${s_name[$i]}" = "$1" ]; then at_place=$i; return; fi; i=$((i + 1)); done; }
if [ "$(cat services.txt 2>/dev/null | tr -d '\n\040-\176' | wc -c | tr -d ' ')" -gt 0 ]; then
  faults=$((faults + 1)); blame "services.txt: IT HOLDS SOMETHING THAT IS NOT PLAIN TEXT, or its line ends were changed"; fi
while IFS= read -r entry || [ -n "$entry" ]; do
  case "$entry" in '' | '#' | '# '*) continue ;; esac
  IFS=' ' read -r name since print page <<< "$entry"
  since_at=$(secs "$since"); place_of "$name"
  if ! [[ "$entry" =~ $SERVICE ]] || [[ "-$name-" = *-demo-* ]] || ! number "$since_at" || [ "$at_place" -ge 0 ]; then
    faults=$((faults + 1)); blame "services.txt: A LINE CANNOT BE READ, or names a service twice: $(echo "$name" | tr -cd '[:print:]')"; continue
  fi
  right=yes; if [ "$(sum "certs/$name.pem")" != "$print" ]; then right=no faults=$((faults + 1)); blame "certs/$name.pem: NOT THE CERTIFICATE THAT services.txt NAMES, or it is gone"; fi
  s_name[$services]=$name s_day[$services]=$since s_since[$services]=$since_at s_right[$services]=$right; services=$((services + 1))
  said_services="$said_services
  $name, from $since. The SHA-256 of certs/$name.pem should be on the service's own page:
    $print
    $page"
done < <(cat services.txt 2>/dev/null | tr -d '\000')

# A receipt is judged by the day it was signed, and not by today: a certificate runs out, and its receipts were good all the same.
# An openssl that cannot be told a day judges by today. Then a certificate that has run out leaves the question open.
dated=no; if openssl ts -help 2>&1 | grep -q -e -attime; then dated=yes; fi
run_out() {  # Whether a certificate in this receipt, or in the service's file, is out of its life today.
  local row one="" ended=1
  while IFS= read -r row; do
    case "$row" in *'BEGIN CERTIFICATE'*) one="" ;; esac
    one="$one$row
"
    case "$row" in *'END CERTIFICATE'*)
      if echo "$one" | openssl x509 -noout >/dev/null 2>&1 && ! echo "$one" | openssl x509 -noout -checkend 0 >/dev/null 2>&1; then ended=0; fi ;; esac
  done < <(cat "$2"; openssl ts -reply -in "$1" -token_out 2>/dev/null | openssl pkcs7 -inform DER -print_certs 2>/dev/null)
  return $ended
}
holds() {  # $1 list, $2 receipt, $3 certificate, $4 the signed time, $5 perhaps -partial_chain. Sets held_by: good, outside or bad.
  local check=(openssl ts -verify -data "$1" -in "$2" -CAfile "$3" ${5:+"$5"})
  held_by=bad
  if [ "$dated" = yes ]; then
    if "${check[@]}" -attime "$4" >/dev/null 2>&1; then held_by=good; elif "${check[@]}" -no_check_time >/dev/null 2>&1; then held_by=outside; fi
  elif "${check[@]}" >/dev/null 2>&1; then held_by=outside; elif run_out "$2" "$3"; then held_by=outside; fi
}

unproved() {  # Closes a run of hours with no receipt. $1: the time of the next receipt, if that list still names them.
  [ "$run" -gt 0 ] || return 0
  notes="$notes
$(one_of "$run" "hour has" "hours have") no receipt that proves a time: $from$([ "$run" = 1 ] || echo " to $to")."
  if [ -n "$1" ]; then notes="$notes
  A list signed later names what stands there, so it existed by $1. It may have been written as late as that, whatever hour it claims."
  else notes="$notes
  No list signed later names what stands there, so nothing here shows when it was written."; fi
  run=0
}

# Convert a checked UTC calendar date without starting date for every list and receipt.
# Leave unusual input to the same system date parsers as before.
utc() {
  local y=$((10#$1)) m=$((10#$2)) d=$((10#$3)) h=$((10#$4)) min=$((10#$5)) sec=$((10#$6))
  local offset=(0 0 31 59 90 120 151 181 212 243 273 304 334)
  local days=(0 31 28 31 30 31 30 31 31 30 31 30 31)
  local leap=0 prev=$((y-1))
  (( y >= 1970 && m >= 1 && m <= 12 && h < 24 && min < 60 && sec < 60 )) || return 1
  if (( y%4 == 0 && (y%100 != 0 || y%400 == 0) )); then days[2]=29; leap=1; fi
  (( d >= 1 && d <= days[m] )) || return 1
  # There were 477 leap years through 1969.
  epoch=$(( ((y-1970)*365 + prev/4 - prev/100 + prev/400 - 477 + offset[m] + (m>2)*leap + d-1)*86400 + h*3600 + min*60 + sec ))
}
iso_time() {
  utc "${1:0:4}" "${1:5:2}" "${1:8:2}" "${1:11:2}" "${1:14:2}" "${1:17:2}" || epoch=$(secs "$1")
}
receipt_time() {
  local pattern='^([A-Z][a-z][a-z])  ?([0-9][0-9]?) ([0-9][0-9]):([0-9][0-9]):([0-9][0-9])([.][0-9]+)? ([0-9]{4}) GMT$' month
  if [[ $1 =~ $pattern ]]; then
    case ${BASH_REMATCH[1]} in
      Jan) month=1;; Feb) month=2;; Mar) month=3;; Apr) month=4;; May) month=5;; Jun) month=6;;
      Jul) month=7;; Aug) month=8;; Sep) month=9;; Oct) month=10;; Nov) month=11;; Dec) month=12;; *) month=0;;
    esac
    if utc "${BASH_REMATCH[7]}" "$month" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}" "${BASH_REMATCH[4]}" "${BASH_REMATCH[5]}"; then
      at_secs=$epoch; return
    fi
  fi
  at_secs=$(signed "$1")
}

# Give awk byte and newline counts independent of its text reader. In particular a reader
# which consumes CR cannot silently approve CRLF. Bound each command line for Windows.
# Only conventional, numeric hour paths enter this stream. No text from a file becomes code.
batch() {
  local dir path
  local files=() manifests=()
  for dir in "$@"; do
    for path in "${dir}manifest.txt" "${dir}status.txt" "${dir}whole.txt"; do
      if [ -f "$path" ]; then
        files[${#files[@]}]=$path
        case "$path" in */manifest.txt) manifests[${#manifests[@]}]=$path ;; esac
      fi
    done
  done
  if [ "${#files[@]}" -gt 0 ]; then wc -lc "${files[@]}" 2>/dev/null; fi
  if [ "${#manifests[@]}" -gt 0 ]; then openssl dgst -sha256 -r "${manifests[@]}" 2>/dev/null; fi
  printf 'folder %s\n' "$@"
}
batches() {
  local dir count=0
  local group=()
  for dir in "${folders[@]}"; do
    [[ "$dir" =~ $regular ]] && [ -d "$dir" ] || continue
    group[$count]=$dir; count=$((count+1))
    if [ "$count" = 128 ]; then batch "${group[@]}"; group=(); count=0; fi
  done
  if [ "$count" -gt 0 ]; then batch "${group[@]}"; fi
}
regular='^stamps/[0-9]{4}/[0-9]{2}/[0-9]{2}/[0-9]{2}/$'

# The same two tests are used in the stream and for separate reads. Keep chain lengths
# as strings: a nineteen-digit count cannot safely be compared as an awk number.
rules='
function manifest_row(row) {
  if(/[^ -~]/ || /  / || /^ / || / $/){odd=1}
  if(row==3 && ($1!="boundary" || NF!=2 || length($2)!=27 || substr($2,20,1)!=".")){odd=1}
  if(row==5 && ($1!="schema" || NF!=2 || length($2)!=64 || $2!~/^[0-9a-f]+$/)){odd=1}
  if(row==6){if($1=="chains" && NF==2 && $2~/^(0|[1-9][0-9]*)$/)c=$2}
  if(row>6){
    n++
    if($1!="chain" || NF!=4 || $3!~/^[0-9]+$/)countbad=1
    if($2 in seen)twice=1
    seen[$2]=1
    if(length($2)!=32 || $2!~/^[0-9a-f]+$/ || ("x" $2)<=("x" prev))odd=1
    if($3=="0" ? $4!="none" : ($3!~/^[1-9][0-9]*$/ || length($3)>19 || length($4)!=71 || $4!~/^s015r1:[0-9a-f]+$/))odd=1
    prev=$2
  }
}
function shape() {
  return (twice?"twice":(countbad||c==""||c!=n+0?"count":(odd?"format":"good")))
}
function status_ok(    i,a,mismatch,partial) {
  split("",reported)
  if($1!=period || $2!="checked" || $3!=boundary)return 0
  i=4
  while(i<=NF && $i!~/^previous=/){
    split($i,a,"=")
    if($i!~/^[a-z0-9-]+=(ok|missing|unnamed|invalid)$/ || a[1] in reported)return 0
    reported[a[1]]=a[2]
    if(a[2]!="ok")partial=1
    i++
  }
  if(i==4 || $i!~/^previous=(held|opening|mismatch)$/)return 0
  mismatch=($i=="previous=mismatch")
  i++
  if($i!~/^whole=(begun|not-read)$/)return 0
  i++
  if($i!~/^last-whole=(never|[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:00:00Z)$/)return 0
  i++
  if($i~/^mismatched-hours=[1-9][0-9]*$/){i++; if($i!~/^last-mismatch=/)return 0; i++}
  while(i<=NF && $i~/^silent=/){
    split(substr($i,8),a,":")
    if(!(a[1] in reported) || reported[a[1]]=="ok")return 0
    i++
  }
  if($i!=("result=" (mismatch?"mismatch":(partial?"incomplete":"stamped"))))return 0
  while(++i<=NF)if(!mismatch || $i!~/^(gone|shorter|rewritten):[0-9a-f]+$/)return 0
  return 1
}'

# Hold only the previous list of chains. A file with unexpected bytes, an unusual path
# or a failed batch read goes through the individual checks below, with their full
# diagnostics. Never infer success from a missing row of the stream.
scan() {
  batches | awk "$rules"'
  function clear(a, k) { for(k in a) delete a[k] }
  function single(path,   line,extra,ok) {
    if(lines[path]!=1) return 0
    ok=((getline line < path)>0 && (getline extra < path)==0)
    close(path)
    if(!ok || length(line)+1!=bytes[path] || line~/[^ -~]/)return 0
    $0=line
    return 1
  }
  function inspect(dir,   list,file,row,size,rc,period_line,made_line,named_line,status,whole,past,key,g,s,r) {
    list=dir "manifest.txt"
    if(!(list in bytes))return 0
    clear(seen); clear(heads); clear(tips)
    odd=twice=countbad=n=0; c=prev=""
    while((rc=(getline < list))>0) {
      row++; size+=length($0)+1
      if(row==1 && $0!="intevia-stamp 1")odd=1
      if(row==2)period_line=$0
      if(row==3)made_line=$0
      if(row==4)named_line=$0
      manifest_row(row)
      if(row>6){heads[$2]=$3; tips[$2]=$4}
    }
    close(list)
    if(rc<0 || row!=lines[list] || size!=bytes[list] || shape()!="good")return 0
    if(period_line!~/^period / || named_line!~/^previous .+/ || made_line!~/^boundary .*[.][0-9]*Z$/)return 0
    period=substr(period_line,8); boundary=substr(made_line,10)
    if(!single(dir "status.txt") || !status_ok())return 0
    status=$0
    file=dir "whole.txt"
    if(file in bytes){
      if(!single(file))return 0
      whole=$0
      if(whole==period " whole=match" || whole==period " whole=mismatch" || index(whole,period " whole=mismatch ")==1)
        completed[dir]=period
    }
    # Only the exact earlier hour at its expected path can answer last-whole.
    if(match(status,/ last-whole=[0-9][^ ]*/)){
      past=substr(status,RSTART+12,RLENGTH-12)
      key=substr(past,1,13); gsub(/[-T]/,"/",key)
      if(completed["stamps/" key "/"]==past)match_past=past
    }
    for(key in older){
      if(!(key in heads))g++
      else if(length(heads[key])<length(older[key]) ||
        (length(heads[key])==length(older[key]) && ("x" heads[key])<("x" older[key])))s++
      else if(("x" heads[key])==("x" older[key]) && tips[key]!=oldtips[key])r++
    }
    clear(older); clear(oldtips)
    for(key in heads){older[key]=heads[key]; oldtips[key]=tips[key]}
    # STREAM ROW: ten fields, in the order of the Bash read into scanned through lost below.
    print dir,period,boundary,substr(named_line,10),status,whole,match_past,digest[list],prior,g+0 " gone, " s+0 " shorter, " r+0 " rewritten"
    prior=list
    return 1
  }
  BEGIN {OFS=sprintf("%c",28)}
  # Only tool output and fixed paths arrive here, never file contents.
  {sub(/\r$/, "")}
  $1=="folder" {
    dir=$2; match_past=""
    if(!inspect(dir))print dir
    next
  }
  NF==3 && $1~/^[0-9]+$/ && $2~/^[0-9]+$/ {lines[$3]=$1; bytes[$3]=$2; next}
  NF==2 && length($1)==64 && $1~/^[0-9a-f]+$/ {sub(/^[*]/,"",$2); digest[$2]=$1}
  '
}

# The two openssl calls for a signed time cannot be combined: verification needs
# the signing instant. On long histories keep four independent readers busy.
# Only the parent writes the report, in the same order as a single reader.
check_reply() {
  local reply=$1 name=$2 loose=$3 list=${1%/*}/manifest.txt details row
  details=$(openssl ts -reply -in "$reply" -text 2>/dev/null)
  at=""
  while IFS= read -r row; do
    case "$row" in "Time stamp: "*) at="${at:+$at$'\n'}${row#Time stamp: }" ;; esac
  done <<< "$details"
  receipt_time "$at"
  if number "$at_secs"; then
    holds "$list" "$reply" "certs/$name.pem" "$at_secs" "$loose"
  elif openssl ts -verify -data "$list" -in "$reply" -CAfile "certs/$name.pem" $loose >/dev/null 2>&1; then
    held_by=unknown
  else held_by=bad; fi
}
reader() {
  local i reply name loose
  for ((i=$1; i<queued; i+=4)); do
    reply=${queue[i]}; name=${reply##*/}; name=${name%.tsr}
    case "-$name-" in *-demo-*) loose="-partial_chain" ;; *) loose="" ;; esac
    check_reply "$reply" "$name" "$loose"
    # The time text is data, never shell syntax. NUL ends each field.
    printf '%s\0' "$reply" "$held_by" "$at_secs" "$at" || return
  done
}
# A temporary line on a terminal only. Erase it before writing the next report line.
progress() {
  if [ -t 2 ]; then printf '\r%-48s\r' "$1" >&2; fi
}
progress "Counting hours and receipts..."
folders=(stamps/*/*/*/*/)
total=${#folders[@]}
queue=() queued=0 taken=0
for reply in stamps/*/*/*/*/*.tsr; do
  [[ "${reply%/*}/" =~ $regular ]] && [ -f "$reply" ] && [ ! -L "$reply" ] || continue
  name=${reply##*/}; name=${name%.tsr}
  [[ "$name" =~ ^$NAME$ ]] || continue
  case "-$name-" in *-demo-*) ;; *)
    place_of "$name"
    [ "$at_place" -ge 0 ] && [ "${s_right[$at_place]}" = yes ] || continue
    # Leave a receipt from before the named hour to the ordinary checks below.
    day=${reply#stamps/}; day=${day%/*}; day=${day//\//-}
    day="${day:0:10}T${day:11:2}:00:00Z"
    [[ "$day" < "${s_day[$at_place]}" ]] && continue ;;
  esac
  queue[$queued]=$reply; queued=$((queued+1))
done
if [ "$queued" -ge 32 ]; then
  exec 3< <(reader 0) 4< <(reader 1) 5< <(reader 2) 6< <(reader 3)
fi
take_reply() {
  local fd source
  if [ "$queued" -ge 32 ] && [ "$taken" -lt "$queued" ] && [ "${queue[$taken]}" = "$reply" ]; then
    fd=$((3+taken%4)); taken=$((taken+1))
    if IFS= read -r -d '' source <&"$fd" && [ "$source" = "$reply" ] &&
       IFS= read -r -d '' held_by <&"$fd" && IFS= read -r -d '' at_secs <&"$fd" &&
       IFS= read -r -d '' at <&"$fd"; then return; fi
  fi
  # A short read, an unusual path or a short history: perform the very same check here.
  check_reply "$reply" "$name" "$loose"
}

before_hash=""
exec 7< <(scan)
for folder in "${folders[@]}"; do
  [ -d "$folder" ] || continue
  list="${folder}manifest.txt" hours=$((hours + 1)) line="" undated=0 good=0 bad=0 wrong=0 read=0 started="" made_at="" follows=0 proof="" because=""
  progress "Checking hour $hours of $total..."
  fast=no known="" fingerprint="" prior="" whole_line="" status_line=""
  # STREAM ROW: the ten fields printed by inspect() in scan above, in the same order.
  if [[ "$folder" =~ $regular ]] &&
     IFS=$'\034' read -r scanned period boundary named status_line whole_line known fingerprint prior lost <&7 &&
     [ "$scanned" = "$folder" ] && [ -n "$period" ] && [ -n "$lost" ]; then
    fast=yes
    made="${boundary%.*}Z"
  else
    known="" fingerprint="" prior=""
    period=$(sed -n '2s/^period //p' "$list" 2>/dev/null | tr -cd '[:print:]')
    named=$(sed -n '4s/^previous //p' "$list" 2>/dev/null | tr -cd '[:print:]')
    made=$(sed -n '3s/^boundary \(.*\)\.[0-9]*Z$/\1Z/p' "$list" 2>/dev/null)
  fi
  if [[ "$period" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z$ ]]; then iso_time "$period"; started=$epoch; fi
  if [[ "$made" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then iso_time "$made"; made_at=$epoch; fi
  hour="$period"
  if ! number "$started"; then hour="$folder" started=""; fi

  # The list: can it be read, is it in its own place, and does it follow the one before it?
  if [ ! -f "$list" ]; then fault "NO LIST"
  else
    place=${period%%:*}; place=${place//-/\/}; place=${place//T/\/}
    if [ -z "$started" ] || { [ "$fast" != yes ] && [ "$(sed -n 1p "$list")" != "intevia-stamp 1" ]; }; then fault "ITS LIST CANNOT BE READ  "
    elif [ "$folder" != "stamps/$place/" ]; then fault "IN ANOTHER HOUR'S FOLDER  "; fi
    if ! number "$made_at"; then fault "THE TIME IT WAS MADE CANNOT BE READ  "; made_at=""
    elif [ "${made%%:*}" != "${period%%:*}" ]; then fault "THE TIME IT WAS MADE IS NOT IN ITS HOUR  "; made_at=""; fi
    # Require the exact wire format even for a list with a receipt. In particular, no prose in a chain field.
    if [ "$fast" != yes ]; then
      shape=$(awk "$rules"' {manifest_row(NR)} END{print shape()}' "$list")
      case "$shape" in
        twice) fault "NAMES A CHAIN TWICE  " ;;
        count) fault "NOT AS MANY CHAINS AS IT SAYS  " ;;
        good) if [ "$(tail -c 1 "$list" | wc -l)" -ne 1 ]; then fault "LIST FORMAT: NO FINAL LINE END  "; fi ;;
        *) fault "LIST FORMAT IS WRONG  " ;;
      esac
    fi
    if [ -n "$before" ] && [ -z "$before_hash" ]; then before_hash=$(openssl dgst -sha256 -r "$before" | cut -c1-64); fi
    if [ -z "$before" ]; then
      if [ "$named" = opening ]; then line="${line}opening"; else fault "EARLIER LISTS MISSING"; fi
    elif [ "$named" = "$before_period $before_hash" ]; then
      follows=1 gap=0
      if number "$started" && number "$before_at"; then gap=$(((started - before_at) / 3600 - 1)); fi
      if [ "$gap" -gt 0 ]; then missing=$((missing + gap)); line="${line}follows after $(one_of "$gap" "missing hour" "missing hours")"; else line="${line}follows"; fi
      if [ "$prior" != "$before" ]; then
        lost=$(awk 'NR==FNR{if($1=="chain"){n[$2]=$3;h[$2]=$4};next} $1=="chain"{if($2 in n){if(length($3)<length(n[$2])||(length($3)==length(n[$2])&&("x"$3)<("x"n[$2])))s++;else if(("x"$3)==("x"n[$2])&&$4!=h[$2])r++;delete n[$2]}} END{for(c in n)g++;print g+0" gone, "s+0" shorter, "r+0" rewritten"}' "$before" "$list")
      fi
      if [ "$lost" != "0 gone, 0 shorter, 0 rewritten" ]; then fault ", CHAINS: $lost"; fi
    else fault "DOES NOT FOLLOW THE LIST BEFORE"
    fi
  fi

  # The receipts.
  held=0 demo=0
  for reply in "$folder"*.tsr "$folder"*.rejected; do
    [ -e "$reply" ] || continue
    held=$((held + 1)) name=${reply%.*}; name=${name##*/}
    case "$name" in *$'\n'*) name=$(basename "${reply%.*}") ;; esac
    if ! [[ "$name" =~ ^$NAME$ ]] || [ -L "$reply" ]; then line="$line  A FILE THAT HAS NO PLACE HERE"; continue; fi  # a fault already, above
    if [ "${reply##*.}" = rejected ]; then line="$line  $name=REJECTED"; continue; fi
    case "-$name-" in *-demo-*) loose="-partial_chain" demos=$((demos + 1)) ;; *) loose="" ;; esac  # a demo alone may rest on its signing certificate
    if [ -z "$loose" ]; then
      place_of "$name"
      if [ "$at_place" -lt 0 ]; then line="$line  $name=NOT A SERVICE THAT INTEVIA NAMES"; continue; fi
      if [ "${s_right[$at_place]}" != yes ]; then fault "  $name=NOT THE CERTIFICATE THAT INTEVIA NAMES"; continue; fi
      if number "$started" && [ "$started" -lt "${s_since[$at_place]}" ]; then line="$line  $name=NOT YET NAMED IN THIS HOUR"; continue; fi
    fi
    take_reply
    if [ "$held_by" = unknown ]; then fault "  $name=ITS TIME CANNOT BE COMPARED"; continue; fi
    if [ "$held_by" = bad ]; then fault "  $name=FAILS ITS CHECK"; continue; fi
    if [ -z "$made_at" ]; then fault "  $name=ITS TIME CANNOT BE COMPARED"; continue; fi
    if [ $((at_secs - made_at)) -gt "$LATE" ] || [ $((made_at - at_secs)) -gt "$EARLY" ]; then fault "  $name=SIGNED AT ANOTHER TIME ($at)"; continue; fi
    if [ "$held_by" = outside ]; then line="$line  $name=ITS DAY CANNOT BE SHOWN TO LIE WITHIN ITS CERTIFICATE'S LIFE ($at)" undated=1 outside=$((outside + 1)); continue; fi
    case "-$name-" in *-demo-*) line="$line  $name=DEMO, not proof ($at)" demo=1 ;; *) line="$line  $name=signed $at" good=$((good + 1)) proof=${proof:-$at} ;; esac
  done
  if [ "$held" = 0 ]; then line="$line  NO RECEIPT"; fi

  # What INTEVIA's own run said of this hour. It is INTEVIA's word: it can add a fault here, and never take one away.
  if [ "$fast" = yes ]; then said=$status_line; else said=$(first "${folder}status.txt"); fi
  result="" begun=0 absent="" spoke=0 silent=""
  if [ -z "$said" ]; then fault "  NO STATUS LINE"
  else
    if [ "$fast" != yes ]; then
      boundary=$(sed -n '3s/^boundary //p' "$list" 2>/dev/null)
      if ! one_line "${folder}status.txt" || ! awk -v period="$period" -v boundary="$boundary" "$rules"' {if(!status_ok())exit 1}' "${folder}status.txt"; then fault "  ITS STATUS IS INCONSISTENT"; fi
    fi
    set -f
    for word in $said; do
      case "$word" in
        *=missing | *=invalid | *=unnamed) absent="$absent $word" ;;
        *=ok) [[ "${word%=ok}" =~ ^[a-z0-9-]+$ ]] || continue
          spoke=1; if [ ! -e "$folder${word%=ok}.tsr" ]; then fault "  ${word%=ok}=RECEIPT GONE"; fi ;;
        silent=*:*) detail=${word#silent=}; silent="$silent, ${detail%%:*} since ${detail#*:}" ;;  # stamp.py alone says after how many lists. The website reads the same word.
        result=*) result=${word#result=} ;;
        previous=mismatch) wrong=1 ;;
        whole=begun) begun=1 ;;
        last-whole=[0-9]*) past=${word#last-whole=}
          # An inconsistent status has already been faulted. Only an hour in the declared form names a path.
          [[ "$past" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z$ ]] || continue
          past=${past:0:13}; past=${past//-/\/}; past=${past//T/\/}
          if [ ! -e "stamps/$past/whole.txt" ]; then fault "  THE RESULT OF THE WHOLE READING AT ${word#last-whole=} IS GONE"
          elif [[ ! "${word#last-whole=}" < "$period" ]] ||
               { [ "$known" != "${word#last-whole=}" ] && ! grep -Eq "^${word#last-whole=} whole=(match$|mismatch( |$))" "stamps/$past/whole.txt"; }; then
            fault "  NO COMPLETED WHOLE READING BEFORE THIS LIST AT ${word#last-whole=}"
          fi ;;
        last-mismatch=*) faults=$((faults + 1)); case "$wrongs " in *" ${word#last-mismatch=} "*) ;; *) fault "  A MISMATCH AT ${word#last-mismatch=} IS NO LONGER SHOWN THERE"; wrongs="$wrongs ${word#last-mismatch=}" ;; esac ;;
      esac
    done
    set +f
    if [[ "$named" = opening && " $said " != *" previous=opening "* ]] || [[ "$named" != opening && " $said " = *" previous=opening "* ]]; then
      fault "  ITS STATUS DISAGREES ABOUT THE OPENING"
    fi
    case "$result" in
      stamped) ;;
      mismatch) wrong=1 ;;
      incomplete) line="$line  (the run reported: incomplete)" ;;
      *) fault "  ITS STATUS HAS NO RESULT" ;;
    esac
  fi
  if [ -e "${folder}whole.txt" ]; then
    if [ "$fast" = yes ] && [ -n "$whole_line" ]; then said=$whole_line; whole_valid=yes
    else
      said=$(first "${folder}whole.txt")
      if one_line "${folder}whole.txt"; then whole_valid=yes; else whole_valid=no; fi
    fi
    if [ "$whole_valid" = no ]; then fault "  THE RESULT OF ITS WHOLE READING CANNOT BE READ"
    elif [ "$begun" != 1 ]; then fault "  WHOLE READING WITHOUT A BEGINNING IN ITS STATUS"
    fi
    case "$said" in
      "$period whole=match") read=1 ;;
      "$period whole=mismatch" | "$period whole=mismatch "*) wrong=1 ;;
      "$period whole=failed") line="$line  (the whole reading failed)" ;;
      *) fault "  THE RESULT OF ITS WHOLE READING CANNOT BE READ" ;;
    esac
  elif [ "$begun" = 1 ]; then line="$line  (a whole reading was begun, and has no result)"; fi
  if [ "$wrong" = 1 ]; then fault "  THE RUN REPORTED A MISMATCH"; wrongs="$wrongs $hour"; fi
  if [ "$read" = 1 ] && [ "$bad" = 0 ]; then whole="$period" whole_at="$started"; fi

  # What this hour adds to the end.
  if [ "$follows" = 0 ]; then unproved ""; fi
  if [ "$good" -gt 0 ]; then unproved "$proof"; proved=$((proved + 1))
  else
    unsigned=$((unsigned + 1)) run=$((run + 1)) to="$hour"
    if [ "$run" = 1 ]; then from="$hour"; fi
  fi
  if [ "$good" -gt 0 ] && [ "$undated" = 0 ] && [ "$result" = stamped ]; then last=complete; else last=incomplete; fi
  newest_good=$good
  # The hours at which the website looks too, by the same clock: this one and the two before it. It tells INTEVIA Support when no status among them
  # has a word that a service answered (UNSIGNED in core/stamp_watch.py). Here that ends with 1, and the receipt of that word must hold as well.
  # Fewer such hours are counted, and are no alarm.
  if number "$started" && [ "$started" -le "$clock" ] && [ $((clock - started)) -lt "$LIST_STOPPED" ]; then recent=1; if [ "$spoke" = 1 ] && [ $((good + undated + demo)) -gt 0 ]; then answered=1; fi; fi
  if [ "$bad" = 1 ]; then faults=$((faults + 1)); blame "$hour: ${because#; }"; fi
  progress ""
  echo "$hour  $line"
  newest="$hour" newest_at="$started"; if [ "$hours" = 1 ]; then first_list="$list" first_hour="$hour"; fi
  if [ -f "$list" ]; then before="$list" before_period="$period" before_at="$started" before_hash=$fingerprint; fi
done
if [ "$hours" = 0 ]; then progress ""; fi
exec 7<&-
if [ "$queued" -ge 32 ]; then exec 3<&- 4<&- 5<&- 6<&-; fi
unproved ""

echo
echo "$(one_of "$hours" "hour" "hours") checked: $proved with a receipt that holds, $unsigned with none. Between the first list and the newest, $(one_of "$missing" "hour has" "hours have") no list at all."
if [ -n "$notes" ]; then echo "${notes#?}"; fi
if [ "$outside" -gt 0 ]; then echo "$(one_of "$outside" "receipt bears" "receipts bear") a day that cannot be shown here to lie within the life of its certificate. That is no sign that anything was changed.$([ "$dated" = yes ] || echo " This computer's openssl judges by today's date alone. OpenSSL 3 can be told the day: check again with it.")"; fi

# How old the newest list is. A clock that is wrong cannot judge it, and then it is not called good.
late=0 stopped=0 unjudged=0 unordered=0 unread=0 partly=0 quiet=0 stray=0 unkept=0
if number "$newest_at"; then
  age=$((clock - newest_at))
  if [ "$age" -lt -300 ]; then unjudged=1; echo "Newest hour: $newest, $last. By this computer's clock it has not come yet, so its age cannot be judged. Is the clock right?"
  elif [ "$age" -ge "$LIST_STOPPED" ]; then
    stopped=1
    echo "Newest hour: $newest, $last. It began $((age / 3600)) hours ago, and one is due each hour. TWO WHOLE HOURS OR MORE WENT BY WITH NO LIST. INTEVIA's stamp has stopped, or later lists were taken out, or this copy is old."
  elif [ "$age" -ge "$LIST_LATE" ]; then
    late=1
    echo "Newest hour: $newest, $last. ONE HOUR IS LATE: the list after it has not come yet. A run can be slow, and one can be missed. That alone is no sign that anything is wrong."
  else echo "Newest hour: $newest, $last. It began $((age / 60)) minutes ago by this computer's clock."; fi
elif [ -n "$newest" ]; then echo "Newest hour: $newest, $last. Its age cannot be judged."; fi
if [ "$recent" = 1 ] && [ "$answered" = 0 ]; then quiet=1; fi
if [ "$last" = incomplete ] && [ "$newest_good" -gt 0 ]; then partly=1; echo "  It has a receipt that holds, and one is enough to show its time. But not every service that INTEVIA asked gave one:${absent:- see the checks above}."; fi

# How old the last reading of the whole record is, by the newest list. In the very first hour it may still be going on.
overdue=0
if number "$whole_at" && number "$newest_at"; then if [ $((newest_at - whole_at)) -gt "$WHOLE_LATE" ]; then overdue=1; fi
elif [ "$hours" -gt 1 ] || [ "$begun" != 1 ] || [ -e "${folder}whole.txt" ]; then overdue=1
else echo "The first whole reading has no result yet. Wait for whole.txt and check again."; fi
echo "INTEVIA says that it last read its whole record, and found it unchanged, at: $whole. That is INTEVIA's word. An hour without a completed whole reading checks only the newest links. Changes to older entries may still be unseen."
if [ "$overdue" = 1 ] && [ "$hours" -gt 0 ]; then echo "  THE READING OF THE WHOLE RECORD IS OVERDUE. It is due once in 24 hours, and $(if [ "$whole" = never ]; then echo "none has ever ended well here"; else echo "the last good one is more than 48 hours older than the newest list"; fi)."; fi

echo "The services that INTEVIA names. Only their receipts are counted:${said_services:- none.}"
if [ -n "$said_services" ]; then echo "  Compare each number yourself. If it is not on the service's own page, its receipts prove nothing."; fi
if [ "$demos" -gt 0 ]; then echo "There are demo receipts here, so this may be a practice run and not INTEVIA's real record."; fi
apart=$(ls -d late/*/*/*/*/*/ 2>/dev/null | wc -l | tr -d ' ')
if [ "$apart" -gt 0 ]; then echo "$(one_of "$apart" "list was" "lists were") overtaken by another run and kept in late/. No hour rests on them. Each says why."; fi

# Published files are never deleted, changed or added to. A copy that holds the repository's history shows whether any was. The
# history is read as bytes: what .gitattributes says of a file, and how this computer's git is set, hide nothing.
keep() { git --no-replace-objects --no-pager -c core.quotePath=false -c log.showSignature=false -c color.ui=false "$@" 2>/dev/null; }
listing() { sed 's/^/\
    /' <(echo "$1" | head -n 20); }
# Whether this copy's history can be read at all. Where it cannot, that is said in the words that are true of this copy, and it is counted.
history=no
if [ ! -e .git ]; then unseen="This copy came without its history, as a ZIP does."
elif ! command -v git >/dev/null 2>&1; then unseen="There is no git on this computer, so the history of this copy could not be read."
else
  asked=$(keep rev-parse --is-shallow-repository --show-prefix); ended=$?
  case "$ended $asked" in
    "0 false") if root=$(set -o pipefail; keep rev-list --first-parent HEAD | tail -n 1) && [ -n "$root" ]; then history=yes; else unseen="The git on this computer could not read the history of this copy. It may be damaged, or hold no commit."; fi ;;
    "0 true") unseen="This is a shallow clone: it was made with the newest commits alone, and not with the whole history." ;;
    "0 --is-shallow-repository"*) unseen="The git on this computer is too old to say whether this copy holds the whole history. Git 2.15 or a later one can." ;;
    "0 "*) unseen="The .git in this folder is no repository, so this copy has no history of its own." ;;
    *) refused=$(git rev-parse HEAD 2>&1 >/dev/null | tr '\n' ' ' | tr -cd '[:print:]' | cut -c1-200)
      case "$refused" in
        *"dubious ownership"* | *"unsafe repository"*) unseen="Git refused to read the history of this copy, because the folder belongs to another user of this computer, or lies on a drive that does not say whose it is. Make a new clone in a folder of your own." ;;
        *) unseen="The git on this computer gave an error, so the history of this copy could not be read. Git said: ${refused:-nothing}" ;;
      esac ;;
  esac
fi
if [ "$history" = yes ]; then
  tab=$'\t'
  progress "Checking the history of this copy..."
  touched=$(keep log --first-parent -m --no-renames --diff-filter=DMT --name-only --format= HEAD -- stamps late certs) || unread=1
  # The files that lie here, against the bytes that the newest commit holds.
  held=$(set -o pipefail; keep ls-tree -r HEAD -- stamps late certs services.txt | sed "s/^[0-9]* [a-z]* \([0-9a-f]*\)$tab/\1 /") || unread=1
  lying=$(echo "$held" | cut -d ' ' -f 2- | while IFS= read -r path; do if [ -f "$path" ] && [ ! -L "$path" ]; then echo "$path"; fi; done)
  here=""
  if hashes=$(set -o pipefail; echo "$lying" | sed '/^$/d' | keep hash-object --no-filters --stdin-paths); then
    here=$(set -o pipefail; comm -23 <(echo "$held" | sort) <(paste -d ' ' <(echo "$hashes") <(echo "$lying") | sort) | cut -d ' ' -f 2-) || unread=1
  else unread=1; fi
  touched=$(set -o pipefail; printf '%s\n%s\n' "$touched" "$here" | sed '/^$/d' | sort -u) || unread=1
  # An hour is published in one commit. Its whole.txt alone may follow, before a second later list is there.
  added=$(set -o pipefail; keep log --reverse --first-parent -m --no-renames --diff-filter=A --name-only --format=tformat:commit: HEAD -- stamps late | awk '
    $0=="commit:"{n++;next} $0==""{next}
    {dir=$0;sub(/\/[^\/]*$/,"",dir);file=substr($0,length(dir)+2)
     if(!(dir in first)){first[dir]=n;if(dir~/^stamps/)place[dir]=++count}
     else if(first[dir]!=n&&!(file=="whole.txt"&&(dir in place)&&!(dir in whole)&&count-place[dir]<2))print
     if(file=="whole.txt")whole[dir]=1}') || unread=1
  progress ""
  if [ -n "$touched" ]; then
    faults=$((faults + 1)); blame "$(one_of "$(echo "$touched" | wc -l | tr -d ' ')" "PUBLISHED FILE WAS" "PUBLISHED FILES WERE") DELETED OR CHANGED AFTERWARDS:$(listing "$touched")"; fi
  if [ -n "$added" ]; then
    faults=$((faults + 1)); blame "$(one_of "$(echo "$added" | wc -l | tr -d ' ')" "FILE WAS" "FILES WERE") ADDED TO AN HOUR THAT WAS ALREADY PUBLISHED:$(listing "$added")"; fi
  # What lies here and is in no commit: the history says nothing of it.
  strays=$(comm -13 <(echo "$held" | cut -d ' ' -f 2- | sort) <(find stamps late certs services.txt ! -type d 2>/dev/null | grep -avE '/(\.DS_Store|Thumbs\.db|desktop\.ini)$' | sort))
  if [ -n "$strays" ] && [ "$unread" = 0 ]; then stray=1; echo "$(one_of "$(echo "$strays" | wc -l | tr -d ' ')" "FILE LIES" "FILES LIE") HERE THAT THE HISTORY OF THIS COPY DOES NOT HOLD, so nothing here shows when they came:$(listing "$strays")"; fi
  begins=$(keep ls-tree -r --name-only "$root" -- stamps) || unread=1
  if echo "$begins" | grep -q 'manifest\.txt$'; then unordered=1; echo "The history of this copy begins with lists already in it, so it cannot show in what order those came. INTEVIA's own repository begins with none."; fi
  # A service's line is never changed or taken out, and it is published before the first hour that it counts for. Each version of
  # services.txt is read, line by line, and compared with the one before it.
  # Preserve a CR as a non-printing byte that text-mode grep cannot drop at a line end.
  # Such a service line never counted for the writer, even if a later edit makes it valid.
  service_bytes() { keep cat-file blob "$1:services.txt" | tr '\r' '\001'; }
  before_lines="" other_form=0
  versions=$(keep rev-list --reverse --first-parent HEAD -- services.txt) || unread=1
  for commit in $versions; do
    # A version that git names and cannot give is not a version without lines.
    entry_file=$(keep ls-tree "$commit" -- services.txt) || { unread=1; break; }
    lines=""
    if [ -n "$entry_file" ]; then
      # An empty file is valid. A failed Git read, even after some output, proves nothing.
      lines=$(set -o pipefail; service_bytes "$commit" | { grep -aE "$SERVICE" || [ "$?" = 1 ]; } | sort -u) || { unread=1; break; }
      odd_line=$(set -o pipefail; service_bytes "$commit" | { grep -avE "$SERVICE|^#( .*)?\$|^\$" || [ "$?" = 1 ]; } | wc -l) || { unread=1; break; }
      if [ "$odd_line" -gt 0 ]; then other_form=1; fi
    fi
    while IFS= read -r entry; do
      [ -n "$entry" ] || continue
      faults=$((faults + 1)); blame "services.txt: THE LINE OF A SERVICE WAS CHANGED OR TAKEN OUT: ${entry%% *}"
    done < <(comm -23 <(echo "$before_lines") <(echo "$lines"))
    already=$(set -o pipefail; keep ls-tree -r --name-only "$commit" -- stamps | sed -n 's|^stamps/\(.*\)/\(.*\)/\(.*\)/\(.*\)/manifest.txt$|\1-\2-\3T\4:00:00Z|p' | sort | tail -n 1) || { unread=1; break; }
    while IFS= read -r entry; do
      [ -n "$entry" ] || continue
      since=${entry#* } since=${since%% *}
      # What came in the very first commit has no order that a copy could show. It is said above, and counted.
      if [ "$commit" != "$root" ] && [[ "$already" > "$since" ]]; then
        faults=$((faults + 1)); blame "services.txt: ${entry%% *} WAS NAMED AFTER ITS DAY. It is said to count from $since, and the list of $already was published before it was named"; fi
    done < <(comm -13 <(echo "$before_lines") <(echo "$lines"))
    before_lines=$lines
  done
  if [ "$unread" = 1 ]; then echo "THE HISTORY OF THIS COPY COULD NOT BE READ by the git on this computer, so nothing here shows whether a file was deleted, changed or added afterwards."
  elif [ -z "$touched$added" ]; then echo "No list, receipt, status or certificate was deleted, changed or added after its hour was published, in the history that this copy holds."; fi
  if [ "$other_form" = 1 ]; then echo "services.txt holds or once held a line that is not of the one form. Such a line names no service, and no receipt rests on it."; fi
  # The check's own files are compared as bytes too. A worktree diff can invoke a configured clean filter
  # and refresh the index. Neither is needed to compare these two fixed paths with HEAD.
  altered() {
    local target=$1 record mode kind expected path actual
    [ -n "$(keep log --first-parent -m --no-renames --diff-filter=DMT --name-only --format= HEAD -- "$target")" ] && return 0
    record=$(keep ls-tree HEAD -- "$target") || return 1
    [ -n "$record" ] || return 1  # no tracked file in HEAD
    IFS=$' \t' read -r mode kind expected path <<< "$record"
    [ "$kind" = blob ] && [ -f "$target" ] && [ ! -L "$target" ] || return 0
    actual=$(keep hash-object --no-filters "$target") || return 1
    [ "$actual" = "$expected" ] || return 0
    if [ "$(keep config --bool core.filemode)" = false ]; then return 1; fi
    if [ "$mode" = 100755 ]; then [ ! -x "$target" ]; else [ -x "$target" ]; fi
  }
  if altered verify.sh; then echo "This check itself was changed since it was first published. The same file is in INTEVIA's code repository: compare the two."; fi
  if altered .gitattributes; then echo ".gitattributes was changed since it was first published. The same file is in INTEVIA's code repository: compare the two."; fi
else
  unread=1
  echo "$unseen So a receipt that was deleted together with every word about it cannot be seen, nor a status that was changed, nor a file that was added long after its hour, nor a certificate or a service that was changed. A full clone shows it."
fi
# Git accepts either line ending for this rule. The stamped files themselves require LF.
if ! awk '$0=="* -text" || $0=="* -text\r" {found=1} END {exit !found}' .gitattributes 2>/dev/null; then unkept=1; echo ".gitattributes IS MISSING HERE, or lacks its line \"* -text\". That is no fault of the record. But without it a clone on Windows can change every line end, and this check cannot run there."; fi
if [ -n "$wrongs" ]; then echo "INTEVIA's own runs reported a mismatch at:$wrongs."; fi

echo
compare() {  # What no copy can show by itself, and what a trustee holds it against.
  echo "WHAT YOU COMPARE, for this copy cannot show it. Whoever may write to the repository can make a whole history at once, in as many commits as he likes, with any dates. The receipts alone show time."
  local commit=""; if [ "$history" = yes ]; then commit=$(keep rev-parse HEAD); fi
  echo "  1. The number of each service above, with the one on the service's own page. If it is not there, its receipts prove nothing, whatever this check ends with."
  echo "  2. These two lists, with what you or another trustee wrote down on an earlier day. The first never changes. The list that was the newest then must still be here, with the same number:"
  echo "     first   $first_hour  $(sum "$first_list")"
  echo "     newest  $newest  $(sum "$before")"
  echo "     To see the number of any hour:  openssl dgst -sha256 stamps/2027/01/12/14/manifest.txt"
  if [ -n "$commit" ]; then
    echo "  3. The newest commit of this copy, with what was written down on an earlier day. The commit of that day must still be in the history. It lets you check whether the recorded commit still lies on this branch: the two lists above would be the same."
    echo "     commit  $commit"
    echo "     On a later day, in a new clone made that day, put the commit that was written down in the place of COMMIT. It should print 1:  git --no-replace-objects rev-list --first-parent HEAD | grep -c COMMIT"
    echo "     On Windows the line needs Git Bash. If it prints 0, first compare the commit letter by letter with what was written down: all 40, in small letters. Look too that the clone is a full one, with no word 'fatal' above the 0. A wrong letter, a capital, a shallow clone and a ZIP print 0 as well. Check the repository and branch too. A zero only shows that the first-parent history read here does not contain that commit. Keep both copies and ask Support."
  else echo "  3. The newest commit, which this copy cannot give, for its history was not read. A full clone gives it. Without it, a status that a new history put right would not show."; fi
  echo "     Write them all down today, with the date, and keep them where INTEVIA cannot change them. If nobody kept any, nothing shows whether an earlier history was replaced."
}
if [ "$faults" -gt 0 ]; then stop_faults; fi
if [ "$hours" = 0 ]; then echo "RESULT: NOT COMPLETE. There is no list here at all."; echo "$ask"; exit 1; fi
if [ "$stopped" = 1 ]; then
  echo "RESULT: THE STAMP HAS STOPPED, or this copy is old. Nothing here shows what happened to the record since $newest. Nothing was found changed before that. First take a new copy of this repository and check again. If it still says this, the stamp has stopped, or later lists were taken out. The watch, when running, checks the last three hours of status reports for Support. You can also ask yourself:"
  echo "$ask"; exit 1
fi
if [ "$quiet" = 1 ]; then
  echo "RESULT: NOT COMPLETE. No list of the last three hours has a receipt that counts together with a reported success. Check both the receipts and the statuses. Nothing was found changed. The watch, when running, checks the last three hours of status reports for Support. You can also ask yourself:"
  echo "$ask"; exit 1
fi
if [ "$whole" = never ] || [ $((unsigned + missing + overdue + unjudged + unordered + unread + late + partly + stray + unkept)) -gt 0 ]; then
  echo "RESULT: NOTHING WRONG WAS FOUND, BUT NOT EVERYTHING IS PROVED."
  if [ $((unsigned + missing)) -gt 0 ]; then echo "  No receipt proves the claimed time of an unsigned hour. A later receipt may bound it as described above."; fi
  if [ "$outside" -gt 0 ]; then echo "  Among them are receipts whose day could not be shown to lie within the life of their certificate."; fi
  if [ "$hours" -gt 0 ] && [ "$newest_good" = 0 ]; then echo "  The newest hour is one of them. A service can be away for an hour. Check again in an hour. The watch reads status reports, which cannot establish that a receipt holds."; fi
  if [ "$partly" = 1 ]; then echo "  The newest hour is proved by one service, and not by every service that INTEVIA asked. That is no alarm.$([ -n "$silent" ] || echo " The latest status does not report a lasting silence.")"; fi
  if [ -n "$silent" ]; then echo "  A service has fallen silent: ${silent#, }. The watch can report it to Support. Check which receipts hold above."; fi
  if [ "$late" = 1 ]; then echo "  One hour is late. Check again in an hour: it may only have been slow."; fi
  if [ "$overdue" = 1 ]; then echo "  The reading of the whole record is overdue, so an old entry that was changed may not have been noticed."; fi
  if [ "$unjudged" = 1 ]; then echo "  Whether the newest list is late could not be judged by this computer's clock."; fi
  if [ "$unread" = 1 ]; then echo "  The history of this copy was not read. A published file that was changed, deleted or added afterwards would not show here. Take a full clone of INTEVIA's own repository, and check that."; fi
  if [ "$stray" = 1 ]; then echo "  Files lie here that this copy's history does not hold. Take a new clone, and check that."; fi
  if [ "$unkept" = 1 ]; then echo "  .gitattributes is missing or incomplete. Tell INTEVIA Support: the file has to be put back."; fi
  if [ "$unordered" = 1 ]; then echo "  This copy's history begins with lists already in it. All of it could have been written in one go. Take a clone of INTEVIA's own repository."; fi
  compare; echo "$ask"; exit 3
fi
echo "RESULT: every hour from the first has a list that follows the one before it, and a receipt that holds from a service named above. That is proof once you have made the comparisons below."
compare
