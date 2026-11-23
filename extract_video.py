#!/usr/bin/env python3

# Arguments: input_file, optional output_file (default is {input_file}.m4s),
# and optional --uuid / --stream for non-interactive usage.
# Supports both HAR (.har) files and Chromium NetLog (chrome-net-export-log.json) files.
# Analyzes available UUID+stream pairs (or uses CLI args), lets the user select one
# in interactive mode, then decodes base64 .m4s chunks and writes them in chronological
# order to {output_file}.

import argparse
import base64
import binascii
import json
import os
import re
import sys
import time
from urllib.parse import urlparse

UUID_RE = re.compile(
    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
)
STREAM_RE = re.compile(r'(?:init|chunk)-stream(\d+)')


def parse_stream_info(url):
    """Extract (uuid, stream_index) from a Resi .m4s segment URL, or None."""
    if '.m4s' not in url:
        return None

    parsed = urlparse(url)
    path = parsed.path

    stream_match = STREAM_RE.search(path) or STREAM_RE.search(url)
    if not stream_match:
        return None
    stream_idx = stream_match.group(1)

    uuid_matches = UUID_RE.findall(path) or UUID_RE.findall(url)
    if uuid_matches:
        video_uuid = uuid_matches[-1]
    else:
        # Fallback to parent path segment before the segment filename if no UUID is present
        parts = [p for p in path.split('/') if p]
        video_uuid = parts[-2] if len(parts) >= 2 else None

    if not video_uuid:
        return None

    return video_uuid, stream_idx


def decode_b64(encoded_text):
    """Decode a base64 string into bytes, returning b'' on empty or invalid input."""
    if not encoded_text:
        return b''
    try:
        return base64.b64decode(encoded_text)
    except (binascii.Error, ValueError):
        return b''


class JsonStreamReader:
    """Streaming JSON reader backed by C-accelerated JSONDecoder.raw_decode."""

    def __init__(self, file_obj, chunk_size=4 * 1024 * 1024):
        self.f = file_obj
        self.chunk_size = chunk_size
        self.buf = ''
        self.pos = 0
        self.eof = False
        self.bytes_consumed = 0
        self.decoder = json.JSONDecoder()

    def position(self):
        return self.bytes_consumed + self.pos

    def _fill(self):
        if self.eof:
            return False
        if self.pos > 0:
            self.bytes_consumed += self.pos
            self.buf = self.buf[self.pos:]
            self.pos = 0
        chunk = self.f.read(self.chunk_size)
        if not chunk:
            self.eof = True
            return False
        self.buf += chunk
        return True

    def _skip_ws(self):
        while True:
            n = len(self.buf)
            while self.pos < n and self.buf[self.pos] in ' \t\r\n':
                self.pos += 1
            if self.pos < n:
                return
            if not self._fill():
                return

    def peek_char(self):
        self._skip_ws()
        if self.pos >= len(self.buf):
            return ''
        return self.buf[self.pos]

    def expect_char(self, ch):
        got = self.peek_char()
        if got != ch:
            raise ValueError(f"Expected '{ch}' at offset {self.position()}, got {got!r}")
        self.pos += 1

    def read_value(self):
        self._skip_ws()
        while True:
            if self.pos >= len(self.buf) and not self._fill():
                raise ValueError(f"Unexpected EOF at offset {self.position()}")
            try:
                val, end_pos = self.decoder.raw_decode(self.buf, self.pos)
                # Ensure a number isn't truncated right at a buffer boundary
                if (
                    end_pos == len(self.buf)
                    and not self.eof
                    and self.buf[self.pos] in '-0123456789'
                ):
                    if self._fill():
                        continue
                self.pos = end_pos
                return val
            except json.JSONDecodeError:
                if self.eof:
                    raise
                if not self._fill():
                    raise

    def iter_array(self):
        self.expect_char('[')
        while True:
            ch = self.peek_char()
            if ch == ']':
                self.pos += 1
                return
            yield self.read_value()
            ch = self.peek_char()
            if ch == ',':
                self.pos += 1
            elif ch == ']':
                self.pos += 1
                return
            else:
                raise ValueError(f"Expected ',' or ']' at offset {self.position()}, got {ch!r}")


def iter_input_records(input_file, fmt='auto', max_bytes=None):
    """Stream records from a HAR or Chrome NetLog file without loading it into memory."""
    with open(input_file, 'r', encoding='utf-8') as f:
        reader = JsonStreamReader(f)
        reader.expect_char('{')
        detected = None

        while True:
            ch = reader.peek_char()
            if ch == '}':
                reader.pos += 1
                break
            if ch == ',':
                reader.pos += 1
                continue
            if not ch:
                break

            key = reader.read_value()
            if not isinstance(key, str):
                raise ValueError(f"Expected object key at offset {reader.position()}")
            reader.expect_char(':')

            if key == 'log' and fmt in ('auto', 'har'):
                detected = 'har'
                reader.expect_char('{')
                while True:
                    sub_ch = reader.peek_char()
                    if sub_ch == '}':
                        reader.pos += 1
                        break
                    if sub_ch == ',':
                        reader.pos += 1
                        continue
                    sub_key = reader.read_value()
                    reader.expect_char(':')
                    if sub_key == 'entries':
                        for entry in reader.iter_array():
                            pos = reader.position()
                            yield ('har_entry', entry, pos)
                            if max_bytes is not None and pos >= max_bytes:
                                return
                    else:
                        reader.read_value()
                return

            elif key == 'constants' and fmt in ('auto', 'netlog'):
                detected = 'netlog'
                constants = reader.read_value()
                yield ('netlog_constants', constants, reader.position())

            elif key == 'events' and fmt in ('auto', 'netlog'):
                detected = 'netlog'
                for event in reader.iter_array():
                    pos = reader.position()
                    yield ('netlog_event', event, pos)
                    if max_bytes is not None and pos >= max_bytes:
                        return
                return

            else:
                reader.read_value()

        if detected is None:
            raise ValueError(
                "Unrecognized input format. Expected a .har file or a "
                "Chrome NetLog (chrome-net-export-log.json) file."
            )


def _parse_netlog_time(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def analyze_file_streaming(input_file, fmt='auto', scan_limit_mb=256):
    """Stream-analyze up to scan_limit_mb of the file to discover UUID+stream pairs."""
    file_size = os.path.getsize(input_file)
    max_bytes = scan_limit_mb * 1024 * 1024 if scan_limit_mb and scan_limit_mb > 0 else None

    streams = {}
    filtered_read_type = None
    raw_read_type = None
    netlog_sources = {}
    missing_raw_bytes_on_m4s = False
    last_pos = 0

    for kind, payload, pos in iter_input_records(input_file, fmt=fmt, max_bytes=max_bytes):
        last_pos = pos

        if kind == 'har_entry':
            url = payload.get('request', {}).get('url', '')
            info = parse_stream_info(url)
            if not info:
                continue
            encoded_text = payload.get('response', {}).get('content', {}).get('text', '')
            seg_bytes = len(decode_b64(encoded_text))
            if info not in streams:
                streams[info] = {'bytes': 0, 'chunks': 0}
            streams[info]['bytes'] += seg_bytes
            if seg_bytes > 0:
                streams[info]['chunks'] += 1

        elif kind == 'netlog_constants':
            event_types = payload.get('logEventTypes', {})
            filtered_read_type = event_types.get('URL_REQUEST_JOB_FILTERED_BYTES_READ')
            raw_read_type = event_types.get('URL_REQUEST_JOB_BYTES_READ')

        elif kind == 'netlog_event':
            source = payload.get('source')
            if not isinstance(source, dict):
                continue
            source_id = source.get('id')
            if source_id is None:
                continue

            rec = netlog_sources.get(source_id)
            if rec is None:
                rec = {
                    'url': '',
                    'info': None,
                    'filtered_bytes': 0,
                    'raw_bytes': 0,
                    'filtered_chunks': 0,
                    'raw_chunks': 0,
                    'missing_bytes': False,
                }
                netlog_sources[source_id] = rec

            params = payload.get('params')
            if not isinstance(params, dict):
                continue

            if not rec['url'] and isinstance(params.get('url'), str):
                rec['url'] = params['url']
                rec['info'] = parse_stream_info(rec['url'])

            ev_type = payload.get('type')
            if ev_type == filtered_read_type or ev_type == raw_read_type:
                b64_data = params.get('bytes')
                if isinstance(b64_data, str) and b64_data:
                    nbytes = len(decode_b64(b64_data))
                    if ev_type == filtered_read_type:
                        rec['filtered_bytes'] += nbytes
                        if nbytes > 0:
                            rec['filtered_chunks'] += 1
                    else:
                        rec['raw_bytes'] += nbytes
                        if nbytes > 0:
                            rec['raw_chunks'] += 1
                elif params.get('byte_count', 0) > 0:
                    rec['missing_bytes'] = True

    for rec in netlog_sources.values():
        info = rec['info']
        if not info:
            continue
        if rec['filtered_chunks'] > 0:
            nbytes = rec['filtered_bytes']
            nchunks = 1
        elif rec['raw_chunks'] > 0:
            nbytes = rec['raw_bytes']
            nchunks = 1
        else:
            nbytes = 0
            nchunks = 0
            if rec['missing_bytes']:
                missing_raw_bytes_on_m4s = True

        if info not in streams:
            streams[info] = {'bytes': 0, 'chunks': 0}
        streams[info]['bytes'] += nbytes
        streams[info]['chunks'] += nchunks

    sampled = max_bytes is not None and last_pos > 0 and last_pos < file_size
    scale = (file_size / last_pos) if sampled else 1.0

    results = [
        {
            'uuid': uuid,
            'stream': stream_idx,
            'bytes': int(stats['bytes'] * scale),
            'sample_bytes': stats['bytes'],
            'chunks': stats['chunks'],
        }
        for (uuid, stream_idx), stats in streams.items()
    ]
    results.sort(key=lambda item: (-item['bytes'], item['uuid'], int(item['stream'])))

    scan_info = {
        'sampled': sampled,
        'scanned_mb': last_pos / (1024 * 1024),
        'total_mb': file_size / (1024 * 1024),
    }
    return results, missing_raw_bytes_on_m4s, scan_info


def select_stream_interactive(streams, scan_info):
    """Display available UUID+stream options with sizes in MB and prompt user selection."""
    if scan_info['sampled']:
        print(
            f"\nAvailable streams found (sampled first {scan_info['scanned_mb']:.1f} MB "
            f"of {scan_info['total_mb']:.1f} MB; sizes estimated):"
        )
    else:
        print("\nAvailable streams found in file:")

    for idx, item in enumerate(streams, start=1):
        size_mb = item['bytes'] / (1024 * 1024)
        if scan_info['sampled']:
            print(
                f"  [{idx}] UUID: {item['uuid']} | Stream: {item['stream']} | "
                f"Est. Size: ~{size_mb:.2f} MB ({item['chunks']} chunks in sample)"
            )
        else:
            print(
                f"  [{idx}] UUID: {item['uuid']} | Stream: {item['stream']} | "
                f"Size: {size_mb:.2f} MB ({item['chunks']} chunks)"
            )

    while True:
        try:
            choice = input(f"\nSelect a stream [1-{len(streams)}] (default: 1): ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nCancelled.")
            sys.exit(1)

        if choice == '':
            selected = streams[0]
            return selected['uuid'], selected['stream']

        if choice.isdigit():
            num = int(choice)
            if 1 <= num <= len(streams):
                selected = streams[num - 1]
                return selected['uuid'], selected['stream']

        print(f"Invalid selection. Please enter a number between 1 and {len(streams)}.")


def extract_file_streaming(
    input_file, video_uuid, stream_idx, output_file, fmt='auto', progress_interval=1.0
):
    """Stream-extract matching .m4s chunks for a given UUID and stream index to output_file."""
    stream_pattern = re.compile(rf'(?:init|chunk)-stream{re.escape(str(stream_idx))}(?![0-9])')
    file_size = os.path.getsize(input_file)

    def matches(url):
        return video_uuid in url and stream_pattern.search(url) and '.m4s' in url

    har_window = []
    filtered_read_type = None
    raw_read_type = None
    request_alive_type = None
    url_request_source_type = None
    phase_end = 2
    netlog_sources = {}
    ignored_sources = set()
    missing_raw_bytes_on_m4s = False

    written_frames = 0
    written_bytes = 0
    last_report = time.monotonic()

    def maybe_report(pos, force=False):
        nonlocal last_report
        if not progress_interval or progress_interval <= 0:
            return
        now = time.monotonic()
        if force or (now - last_report) >= progress_interval:
            pct = (pos / file_size * 100.0) if file_size > 0 else 100.0
            mb = written_bytes / (1024 * 1024)
            print(
                f"Progress: {written_frames} frames | {mb:.2f} MB | {pct:.1f}% read",
                flush=True,
            )
            last_report = now

    with open(output_file, 'wb') as out_f:
        def write_netlog_rec(rec):
            nonlocal written_frames, written_bytes, missing_raw_bytes_on_m4s
            if not rec['url'] or not matches(rec['url']):
                return
            chunks = rec['filtered_chunks'] or rec['raw_chunks']
            if not chunks:
                if rec['missing_bytes']:
                    missing_raw_bytes_on_m4s = True
                return
            chunks.sort(key=lambda item: (item[0], item[1]))
            seg_bytes = 0
            for _, _, data in chunks:
                out_f.write(data)
                seg_bytes += len(data)
            if seg_bytes > 0:
                written_frames += 1
                written_bytes += seg_bytes

        def flush_netlog(flush_all=False):
            while netlog_sources:
                earliest_id = min(
                    netlog_sources,
                    key=lambda sid: (netlog_sources[sid]['start_time'], sid),
                )
                rec = netlog_sources[earliest_id]
                if not flush_all and not rec['done'] and len(netlog_sources) <= 32:
                    break
                del netlog_sources[earliest_id]
                if not flush_all and not rec['done']:
                    ignored_sources.add(earliest_id)
                write_netlog_rec(rec)

        for seq_idx, (kind, payload, pos) in enumerate(iter_input_records(input_file, fmt=fmt)):
            if kind == 'har_entry':
                url = payload.get('request', {}).get('url', '')
                if matches(url):
                    encoded_text = payload.get('response', {}).get('content', {}).get('text', '')
                    binary_data = decode_b64(encoded_text)
                    if binary_data:
                        sort_key = (payload.get('startedDateTime', ''), seq_idx)
                        har_window.append((sort_key, binary_data))
                        if len(har_window) > 16:
                            har_window.sort(key=lambda item: item[0])
                            _, data = har_window.pop(0)
                            out_f.write(data)
                            written_frames += 1
                            written_bytes += len(data)

            elif kind == 'netlog_constants':
                event_types = payload.get('logEventTypes', {})
                filtered_read_type = event_types.get('URL_REQUEST_JOB_FILTERED_BYTES_READ')
                raw_read_type = event_types.get('URL_REQUEST_JOB_BYTES_READ')
                request_alive_type = event_types.get('REQUEST_ALIVE')
                url_request_source_type = payload.get('logSourceType', {}).get('URL_REQUEST')
                phase_end = payload.get('logEventPhase', {}).get('PHASE_END', 2)

            elif kind == 'netlog_event':
                source = payload.get('source')
                if not isinstance(source, dict):
                    maybe_report(pos)
                    continue
                if url_request_source_type is not None and source.get('type') != url_request_source_type:
                    maybe_report(pos)
                    continue
                source_id = source.get('id')
                if source_id is None or source_id in ignored_sources:
                    maybe_report(pos)
                    continue

                rec = netlog_sources.get(source_id)
                if rec is None:
                    event_time = _parse_netlog_time(payload.get('time'), 0)
                    start_time = _parse_netlog_time(source.get('start_time'), event_time)
                    rec = {
                        'url': '',
                        'start_time': start_time,
                        'source_id': source_id,
                        'filtered_chunks': [],
                        'raw_chunks': [],
                        'done': False,
                        'missing_bytes': False,
                    }
                    netlog_sources[source_id] = rec

                ev_type = payload.get('type')
                params = payload.get('params')
                if isinstance(params, dict):
                    if not rec['url'] and isinstance(params.get('url'), str):
                        rec['url'] = params['url']
                        if not matches(rec['url']):
                            del netlog_sources[source_id]
                            ignored_sources.add(source_id)
                            maybe_report(pos)
                            continue

                    if ev_type == filtered_read_type or ev_type == raw_read_type:
                        b64_data = params.get('bytes')
                        if isinstance(b64_data, str) and b64_data:
                            binary_data = decode_b64(b64_data)
                            if binary_data:
                                ev_time = _parse_netlog_time(payload.get('time'), rec['start_time'])
                                if ev_type == filtered_read_type:
                                    if rec['raw_chunks']:
                                        rec['raw_chunks'].clear()
                                    rec['filtered_chunks'].append((ev_time, seq_idx, binary_data))
                                elif not rec['filtered_chunks']:
                                    rec['raw_chunks'].append((ev_time, seq_idx, binary_data))
                        elif params.get('byte_count', 0) > 0:
                            rec['missing_bytes'] = True

                if ev_type == request_alive_type and payload.get('phase') == phase_end:
                    rec['done'] = True
                    flush_netlog(flush_all=False)
                elif len(netlog_sources) > 32:
                    flush_netlog(flush_all=False)

            maybe_report(pos)

        har_window.sort(key=lambda item: item[0])
        for _, data in har_window:
            out_f.write(data)
            written_frames += 1
            written_bytes += len(data)
        har_window.clear()

        flush_netlog(flush_all=True)

    total_mb = written_bytes / (1024 * 1024)
    print(f"Success! Processed {written_frames} frames ({total_mb:.2f} MB).")
    print(f"Output saved to: {output_file}")
    return written_frames, missing_raw_bytes_on_m4s


def parse_args():
    parser = argparse.ArgumentParser(
        description="Analyze a HAR or Chrome NetLog export and extract Resi.io .m4s video/audio streams."
    )
    parser.add_argument(
        'input_file',
        help="Path to the input .har or chrome-net-export-log.json file",
    )
    parser.add_argument(
        'output_file_pos',
        nargs='?',
        metavar='output_file',
        help="Optional output .m4s file path (default: <input_file>.<uuid>.stream<id>.m4s)",
    )
    parser.add_argument(
        '-o', '--output',
        dest='output_file',
        help="Output .m4s file path (default: <input_file>.<uuid>.stream<id>.m4s)",
    )
    parser.add_argument(
        '-u', '--uuid',
        help="Video UUID to extract (combine with --stream for non-interactive mode)",
    )
    parser.add_argument(
        '-s', '--stream',
        help="Stream index to extract, e.g. 0 or 1 (combine with --uuid for non-interactive mode)",
    )
    parser.add_argument(
        '-f', '--format',
        choices=['auto', 'har', 'netlog'],
        default='auto',
        help="Input file format (default: auto-detect)",
    )
    parser.add_argument(
        '--scan-limit-mb',
        type=int,
        default=256,
        help="Max MB to scan during interactive stream discovery (default: 256; 0 for full scan)",
    )
    parser.add_argument(
        '--progress-interval',
        type=float,
        default=1.0,
        help="Seconds between progress updates during extraction (default: 1.0; 0 to disable)",
    )
    return parser.parse_args()


def default_output_path(input_file, video_uuid, stream_idx):
    """Build default output path containing UUID and stream ID."""
    safe_uuid = re.sub(r'[^A-Za-z0-9._-]', '_', str(video_uuid))
    return f"{input_file}.{safe_uuid}.stream{stream_idx}.m4s"


def main():
    args = parse_args()
    input_file = args.input_file
    explicit_output = args.output_file or args.output_file_pos

    if not os.path.isfile(input_file):
        print(f"Error: The file {input_file} was not found.")
        sys.exit(1)

    try:
        if args.uuid is not None and args.stream is not None:
            output_file = explicit_output or default_output_path(input_file, args.uuid, args.stream)
            print(f"Streaming {input_file}...")
            chunks, missing_raw_bytes = extract_file_streaming(
                input_file,
                args.uuid,
                args.stream,
                output_file,
                fmt=args.format,
                progress_interval=args.progress_interval,
            )
            if chunks == 0:
                if missing_raw_bytes:
                    print(
                        "Error: NetLog contains .m4s requests without response body bytes. "
                        "Re-capture in chrome://net-export/ with 'Include raw bytes' enabled."
                    )
                else:
                    print(
                        f"Warning: No matching chunks found for UUID '{args.uuid}' and stream '{args.stream}'."
                    )
                sys.exit(1)
            return

        print(f"Analyzing {input_file}...")
        streams, missing_raw_bytes, scan_info = analyze_file_streaming(
            input_file, fmt=args.format, scan_limit_mb=args.scan_limit_mb
        )
        if args.uuid is not None:
            streams = [s for s in streams if args.uuid in s['uuid']]
        if args.stream is not None:
            streams = [s for s in streams if s['stream'] == str(args.stream)]

        if not streams:
            if scan_info['sampled']:
                print(
                    f"Error: No matching .m4s streams found in first {scan_info['scanned_mb']:.1f} MB. "
                    "Try --scan-limit-mb 0 to scan the full file."
                )
            else:
                print("Error: No matching .m4s streams found in the input file.")
            sys.exit(1)

        if missing_raw_bytes and all(s['bytes'] == 0 for s in streams):
            print(
                "Error: NetLog contains .m4s requests, but no response body bytes were captured. "
                "Re-capture in chrome://net-export/ with 'Include raw bytes' enabled."
            )
            sys.exit(1)

        selected_uuid, selected_stream = select_stream_interactive(streams, scan_info)
        output_file = explicit_output or default_output_path(
            input_file, selected_uuid, selected_stream
        )
        print(f"\nExtracting UUID {selected_uuid}, stream {selected_stream}...")
        extract_file_streaming(
            input_file,
            selected_uuid,
            selected_stream,
            output_file,
            fmt=args.format,
            progress_interval=args.progress_interval,
        )

    except (json.JSONDecodeError, ValueError) as e:
        print(f"Error: Failed to parse {input_file}: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"An error occurred: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
