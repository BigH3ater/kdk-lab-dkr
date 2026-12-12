#!/usr/bin/env bash
# make-preroll.sh -- render an animated title-card pre-roll for NeXroll with
# ffmpeg only, then check that the Apple TV (Neptune / AVPlayer) will direct
# play it with sound. docs/services/nexroll.md, "Making a pre-roll".
#
# Output spec (direct play on Apple TV 4K and Jellyfin web, no transcode):
#   MP4, +faststart, video and audio interleaved per frame
#   H.264 High@4.1, yuv420p, BT.709 SDR tags, 1920x1080, 24000/1001 fps
#     (the film rate: with Match Frame Rate on, the TV does not re-sync between
#     the pre-roll and the movie)
#   AAC-LC 48 kHz stereo, two-pass loudnorm to -24 LUFS / -2 dBTP
#   start_time 0 on both streams (AVPlayer mutes a track that starts negative)
#
# Audio is either a file you supply (--music; only use music you have the
# rights to) or a generated synth swell. No third-party footage or music is
# downloaded or committed.
#
# Usage:
#   make-preroll.sh --title "KDK Cinema" [--subtitle "kmkdp.com presents"]
#                   [--logo logo.png] [--music track.flac] [--duration 10]
#                   [--fps 24000/1001] [--size 1920x1080] [--lufs -24]
#                   [--font /path/Font.ttf] [--subfont /path/Font.ttf]
#                   [--color 0x0b1020] [--accent 0xd4a852] --out out.mp4
#   make-preroll.sh --check existing.mp4     # only run the checks
#
# Exit 0 = rendered and every check passed; 1 = a check failed; 2 = usage.
set -euo pipefail

TITLE="" SUBTITLE="" LOGO="" MUSIC="" OUT="" CHECK_ONLY=""
DURATION=10 FPS="24000/1001" SIZE="1920x1080" LUFS=-24 TP=-2
COLOR="0x0b1020" ACCENT="0xd4a852"
FONT="" SUBFONT=""

die() { echo "make-preroll: $*" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --title) TITLE="$2"; shift 2 ;;
    --subtitle) SUBTITLE="$2"; shift 2 ;;
    --logo) LOGO="$2"; shift 2 ;;
    --music) MUSIC="$2"; shift 2 ;;
    --duration) DURATION="$2"; shift 2 ;;
    --fps) FPS="$2"; shift 2 ;;
    --size) SIZE="$2"; shift 2 ;;
    --lufs) LUFS="$2"; shift 2 ;;
    --font) FONT="$2"; shift 2 ;;
    --subfont) SUBFONT="$2"; shift 2 ;;
    --color) COLOR="$2"; shift 2 ;;
    --accent) ACCENT="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --check) CHECK_ONLY="$2"; shift 2 ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
done

if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then die "ffmpeg and ffprobe are required"; fi

# ---------------------------------------------------------------- checks ----
# Every check prints one line; any FAIL makes the script exit 1.
check() {
  local f="$1" fail=0 line
  [ -s "$f" ] || { echo "FAIL  $f is missing or empty"; return 1; }
  echo "== checks: $f"

  # Streams: codec, profile, pix_fmt, size, rate, start_time.
  while IFS= read -r line; do
    echo "      $line"
    case "$line" in
      *"start_time=0.000000"*) ;;
      *) echo "FAIL  start_time is not 0 (AVPlayer mutes a negative-ts track)"; fail=1 ;;
    esac
  done < <(ffprobe -v error -show_entries stream=index,codec_type,codec_name,profile,pix_fmt,width,height,r_frame_rate,start_time,channels,sample_rate,color_transfer \
             -of compact=p=0 "$f")

  local vcodec acodec
  vcodec=$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "$f")
  acodec=$(ffprobe -v error -select_streams a:0 -show_entries stream=codec_name -of csv=p=0 "$f")
  case "$vcodec" in h264|hevc) echo "ok    video codec $vcodec" ;; *) echo "FAIL  video codec '$vcodec' (want h264 or hevc)"; fail=1 ;; esac
  case "$acodec" in aac|ac3|eac3) echo "ok    audio codec $acodec" ;; *) echo "FAIL  audio codec '$acodec' (want aac, ac3 or eac3)"; fail=1 ;; esac

  # Faststart: the moov atom must come before mdat.
  local first
  first=$(ffprobe -v trace "$f" 2>&1 | grep -o "type:'\(moov\|mdat\)'" | head -1 || true)
  if [ "$first" = "type:'moov'" ]; then echo "ok    faststart (moov before mdat)"
  else echo "FAIL  moov is not before mdat (remux with -movflags +faststart)"; fail=1; fi

  # Interleave: walking the packets in FILE order (byte position; ffprobe's
  # MP4 demuxer hands them out in timestamp order, which hides a bad layout),
  # how far (seconds) does one stream run ahead of the other? A player reading
  # sequentially wants < 1 s.
  local gap
  gap=$(ffprobe -v error -show_entries packet=stream_index,dts_time,pos -of compact=p=0 "$f" | awk -F'|' '
      { s = ""; t = ""; p = ""
        for (i = 1; i <= NF; i++) { split($i, kv, "=")
          if (kv[1] == "stream_index") s = kv[2]; else if (kv[1] == "dts_time") t = kv[2]; else if (kv[1] == "pos") p = kv[2] }
        if (t != "N/A" && p != "N/A" && p != "") print p, s, t }' | sort -n -k1,1 | awk '
      { last[$2] = $3; if ((0 in last) && (1 in last)) { d = last[0] - last[1]; if (d < 0) d = -d; if (d > m) m = d } }
      END { printf "%.3f", m + 0 }')
  if awk -v g="$gap" 'BEGIN { exit !(g < 1.0) }'; then echo "ok    interleave: max A/V lead ${gap}s"
  else echo "FAIL  interleave: max A/V lead ${gap}s (want < 1 s; -max_interleave_delta 0)"; fail=1; fi

  # Loudness: integrated LUFS and true peak of the finished file.
  local stats i tp
  stats=$(ffmpeg -hide_banner -nostats -i "$f" -map 0:a:0 -af ebur128=peak=true -f null - 2>&1 | tail -14)
  i=$(printf '%s\n' "$stats" | awk '/I:/ {print $2; exit}')
  tp=$(printf '%s\n' "$stats" | awk '/Peak:/ {print $2; exit}')
  if awk -v i="$i" -v t="$LUFS" 'BEGIN { d = i - t; if (d < 0) d = -d; exit !(d <= 1.5) }'; then
    echo "ok    loudness ${i} LUFS (target ${LUFS} +/- 1.5)"
  else echo "FAIL  loudness ${i} LUFS (target ${LUFS} +/- 1.5)"; fail=1; fi
  if awk -v p="$tp" 'BEGIN { exit !(p <= -1.0) }'; then echo "ok    true peak ${tp} dBTP (<= -1)"
  else echo "FAIL  true peak ${tp} dBTP (want <= -1)"; fail=1; fi

  local dur
  dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")
  echo "      duration ${dur}s, $(( $(stat -c %s "$f") / 1024 )) KiB"
  return $fail
}

if [ -n "$CHECK_ONLY" ]; then
  check "$CHECK_ONLY"; exit $?
fi

[ -n "$TITLE" ] || die "--title is required"
[ -n "$OUT" ] || die "--out is required"
case "$OUT" in *.mp4) ;; *) die "--out must end in .mp4" ;; esac
[ -z "$LOGO" ] || [ -f "$LOGO" ] || die "logo not found: $LOGO"
[ -z "$MUSIC" ] || [ -f "$MUSIC" ] || die "music not found: $MUSIC"

pick_font() {  # first existing file from the arguments
  local f; for f in "$@"; do [ -f "$f" ] && { echo "$f"; return; }; done
}
# Fonts: the NeXroll image ships its generator fonts under /app/assets/fonts and
# DejaVu/Liberation; a Debian/Ubuntu laptop has DejaVu.
[ -n "$FONT" ] || FONT=$(pick_font /app/assets/fonts/Cinzel-Variable.ttf \
  /usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf \
  /usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf)
[ -n "$SUBFONT" ] || SUBFONT=$(pick_font /app/assets/fonts/Oswald-Variable.ttf \
  /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf \
  /usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf)
[ -f "$FONT" ] || die "no title font found; pass --font /path/to/font.ttf"
[ -f "$SUBFONT" ] || SUBFONT="$FONT"

W=${SIZE%x*}; H=${SIZE#*x}
D=$DURATION
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

# drawtext reads the text from files so quotes, colons and % need no escaping.
printf '%s' "$TITLE" > "$TMP/title.txt"
printf '%s' "$SUBTITLE" > "$TMP/subtitle.txt"

# Timeline (seconds): background fades in 0-1; title fades in 1.0-2.2 while
# rising 30 px; accent rule sweeps out 1.6-3.0; subtitle fades in 2.4-3.4;
# everything fades to black over the last 1.2 s. Title size follows height.
FS=$(( H * 11 / 100 )); SFS=$(( H * 32 / 1000 ))
OUTSTART=$(awk -v d="$D" 'BEGIN { printf "%.3f", d - 1.2 }')
ty="(h/2-text_h/2-${H}*0.03)+30*max(0\,1-(t-1)/1.6)"   # eases up into place
ta="if(lt(t\,1)\,0\,min(1\,(t-1)/1.2))"
sa="if(lt(t\,2.4)\,0\,min(1\,(t-2.4)/1.0))"

vf="[0:v]format=yuv420p,vignette=PI/4.5[bg];"
# Accent rule under the title: a 4 px bar that grows from the centre.
BW=$(( W * 36 / 100 / 2 * 2 ))
vf+="color=c=${ACCENT}:s=${BW}x4:r=${FPS}:d=${D},format=yuva444p,"
vf+="geq=lum='lum(X\,Y)':cb='cb(X\,Y)':cr='cr(X\,Y)':a='255*lte(abs(X-W/2)\,W/2*clip((T-1.6)/1.4\,0\,1))'[barc];"
vf+="[bg][barc]overlay=x='(W-w)/2':y='H/2+${H}*0.075':eval=frame[b1];"
vf+="[b1]drawtext=fontfile='${FONT}':textfile='${TMP}/title.txt':fontsize=${FS}:fontcolor=0xF5F1E6:"
vf+="x=(w-text_w)/2:y='${ty}':alpha='${ta}':shadowcolor=black@0.6:shadowx=0:shadowy=4"
if [ -n "$SUBTITLE" ]; then
  vf+=",drawtext=fontfile='${SUBFONT}':textfile='${TMP}/subtitle.txt':fontsize=${SFS}:fontcolor=${ACCENT}:"
  vf+="x=(w-text_w)/2:y='h/2+${H}*0.105':alpha='${sa}'"
fi
vf+="[b2];"

inputs=(-f lavfi -i "gradients=s=${W}x${H}:r=${FPS}:d=${D}:c0=${COLOR}:c1=0x1b2540:c2=0x05070d:n=3:speed=0.004:seed=7")
next=1
if [ -n "$LOGO" ]; then
  inputs+=(-loop 1 -framerate "$FPS" -t "$D" -i "$LOGO")
  LH=$(( H * 18 / 100 ))
  vf+="[${next}:v]scale=-2:${LH},format=yuva420p,fade=t=in:st=0.6:d=1.2:alpha=1[logo];"
  vf+="[b2][logo]overlay=x='(W-w)/2':y='H/2-${H}*0.30':shortest=1[b3];"
  vlast="b3"; next=$((next + 1))
else
  vlast="b2"
fi
vf+="[${vlast}]fade=t=in:st=0:d=0.8,fade=t=out:st=${OUTSTART}:d=1.2,setsar=1,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v]"

# Audio: the supplied file, or a soft major-chord swell with a low hit when the
# title lands. Either way trimmed to the clip and faded with the picture.
if [ -n "$MUSIC" ]; then
  ain=(-i "$MUSIC")
  af="[0:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:${D},asetpts=N/SR/TB"
else
  ain=(-f lavfi -i "aevalsrc=exprs='(0.16*sin(2*PI*110*t)+0.12*sin(2*PI*164.81*t)+0.10*sin(2*PI*220*t)+0.07*sin(2*PI*277.18*t)+0.05*sin(2*PI*329.63*t))*min(1\,t/2.2)*(1+0.08*sin(2*PI*0.5*t))+0.5*sin(2*PI*55*t)*exp(-3*max(0\,t-1))*gte(t\,1)':c=stereo:s=48000:d=${D}")
  af="[0:a]aecho=0.8:0.6:180|360:0.25|0.15"
fi
af+=",afade=t=in:st=0:d=0.3,afade=t=out:st=${OUTSTART}:d=1.2"

echo "== render: '${TITLE}' ${W}x${H} @ ${FPS} for ${D}s -> ${OUT}"
# Audio stage: the un-normalised mix as 48 kHz PCM.
ffmpeg -hide_banner -loglevel error -y "${ain[@]}" -filter_complex "${af}[a]" -map '[a]' \
  -t "$D" -c:a pcm_s24le -ar 48000 -ac 2 "$TMP/stage.wav"

# Loudness, pass 1: measure.
json=$(ffmpeg -hide_banner -nostats -i "$TMP/stage.wav" \
  -af "loudnorm=I=${LUFS}:TP=${TP}:LRA=11:print_format=json" -f null - 2>&1 | sed -n '/^{/,/^}/p')
get() { printf '%s\n' "$json" | awk -F'"' -v k="$1" '$2 == k { print $4 }'; }
MI=$(get input_i); MTP=$(get input_tp); MLRA=$(get input_lra); MTH=$(get input_thresh); OFF=$(get target_offset)
[ -n "$MI" ] || die "loudnorm measurement failed"

# Final: encode the picture, loudnorm pass 2 on the audio (linear = one gain,
# no pumping), AAC, interleave per frame, moov first. The MP4 muxer's edit
# list starts both tracks at 0 (no -avoid_negative_ts: shifting the packets
# instead leaves a positive start_time on both).
ffmpeg -hide_banner -loglevel error -y "${inputs[@]}" -i "$TMP/stage.wav" \
  -filter_complex "${vf};[${next}:a]loudnorm=I=${LUFS}:TP=${TP}:LRA=11:measured_I=${MI}:measured_TP=${MTP}:measured_LRA=${MLRA}:measured_thresh=${MTH}:offset=${OFF}:linear=true,aresample=48000[a]" \
  -map '[v]' -map '[a]' -t "$D" \
  -c:v libx264 -preset slow -crf 16 -profile:v high -level:v 4.1 -pix_fmt yuv420p \
  -g 48 -bf 2 -color_primaries bt709 -color_trc bt709 -colorspace bt709 -color_range tv \
  -c:a aac -b:a 192k -ar 48000 -ac 2 \
  -max_interleave_delta 0 -movflags +faststart \
  -metadata title="$TITLE" -metadata:s:a:0 language=eng -metadata:s:v:0 language=und \
  "$OUT"

check "$OUT"
