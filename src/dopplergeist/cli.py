import argparse
import errno
from contextlib import suppress
from difflib import get_close_matches
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .contracts import MAX_RUNTIME_S
from .geography import COUNTRIES_URL


OPERATOR_SETTINGS = {
    "cache_root", "discovery", "filters", "flight_index_scope", "flight_indexes", "max_acquisition_days", "max_distance_m", "offline",
    "plot_event_details", "refine_finalists", "refine_radius_m", "resume_legacy_first_batch", "search_budget",
    "search_workers", "sound_speed_mps", "spectral_comparison", "terrain"}



def operator_config(path, online, saved=None):
    config = json.loads(Path(path).read_text()) if path else dict(saved or {})
    if not isinstance(config, dict):
        raise ValueError("Operator configuration must be a JSON object")
    if config.get("flight_index_scope", "daily") not in ("daily", "overview"):
        raise ValueError("flight_index_scope must be daily or overview")
    if path:
        for name in config.keys() - OPERATOR_SETTINGS:
            similar = get_close_matches(name, OPERATOR_SETTINGS, 1)
            raise ValueError(f"{path} has an unknown setting: {name}." +
                             (f" Did you mean {similar[0]}?" if similar else ""))
        # The job keeps these paths, and may be searched again from another folder.
        for section, name in ((config, "cache_root"), (config, "flight_indexes"),
                              (config.get("terrain"), "rasters"), (config.get("terrain"), "geoid_raster")):
            value = section.get(name) if isinstance(section, dict) else None
            if isinstance(value, str):
                section[name] = os.path.abspath(value)
            elif isinstance(value, list):
                section[name] = [os.path.abspath(item) if isinstance(item, str) else item for item in value]
    if online:
        config.setdefault("cache_root", str(Path.home() / ".cache" / "dopplergeist"))
        config["offline"] = False
    return config


def positive_runtime(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Runtime must be positive and finite")
    return number


def positive_int(value):
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Value must be a positive integer") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("Value must be a positive integer")
    return number


def listen_port(value):
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Port must be between 0 and 65535") from error
    if not 0 <= number <= 65535:
        raise argparse.ArgumentTypeError("Port must be between 0 and 65535")
    return number


def job_identifier(value):
    if not re.fullmatch("[0-9a-f]{6,32}",value):
        raise argparse.ArgumentTypeError("job_id must be the 32-character job identifier, or at least its first 6 characters")
    return value


def country_code(value):
    from .geography import public_profiles
    code={"UK":"GB"}.get(value.upper(),value.upper())
    if code not in {profile["country"] for profile in public_profiles()}:
        raise argparse.ArgumentTypeError(f"unknown country code {value!r}. The codes are listed at {COUNTRIES_URL}")
    return code


def complete_job_id(args, parser):
    """Replace the first characters of a job ID with the ID of the saved job.

    A complete ID must belong to a saved job, unless a running service manages it.
    """
    root=Path(args.jobs or "jobs")
    if len(args.job_id)==32:
        local=args.jobs is not None and (args.command=="cancel" or not getattr(args,"server_url",None))
        if local and not (root/args.job_id/"result.json").is_file():
            parser.error(f"No job {args.job_id} in {root.resolve()}. List the saved jobs with: dopplergeist jobs --jobs {root}")
        return
    matches=sorted(path.parent.name for path in root.glob(f"{args.job_id}*/result.json"))
    if len(matches)!=1:
        parser.error(f"{len(matches) or 'No'} jobs in {root} start with {args.job_id}. Use the full 32-character job ID.")
    args.job_id=matches[0]


def post_job_action(server_url, job_id, action, parser, body=None):
    url=server_url.rstrip("/")+f"/api/jobs/{job_id}/{action}"
    request=Request(url,data=b"" if body is None else json.dumps(body).encode(),method="POST",
                    headers={} if body is None else {"Content-Type":"application/json"})
    try:
        with urlopen(request,timeout=10) as response:
            body=response.read()
    except HTTPError as exc:
        try:
            detail=json.loads(exc.read()).get("error",str(exc))
        except (AttributeError,ValueError):
            detail=str(exc)
        parser.error(f"Could not {action} job {job_id}: HTTP {exc.code}: {detail}")
    except (URLError,ValueError) as exc:
        hint="; for a job started on the command line, add --jobs DIRECTORY" if action=="cancel" else ""
        parser.error(f"Could not reach job service at {server_url}: {exc}{hint}")
    try:
        return json.loads(body)
    except ValueError as exc:
        parser.error(f"Job service returned invalid JSON when requesting {action} for {job_id}: {exc}")


def add_search_arguments(command):
    command.add_argument("--start-utc",help="Earliest UTC recording start, including explicit timezone")
    command.add_argument("--end-utc",help="Latest UTC recording start; without it, the earliest is taken as exact")
    command.add_argument("--time-source",help="How the recording start window was established")
    command.add_argument("--country",type=country_code,metavar="CODE",
                         help="Receiver country as an ISO 3166-1 alpha-2 code: US (CONUS, default), DE (Germany), ES (Spain), FR (metropolitan France, including Corsica), IT (Italy, including Sicily and Sardinia), or any other country listed at "+COUNTRIES_URL)
    command.add_argument("--bounds",type=float,nargs=4,metavar=("WEST", "SOUTH", "EAST", "NORTH"),
                         help="Limit the selected country profile to a WGS84 rectangle in decimal degrees")
    command.add_argument("--jobs",default="jobs",help="Persistent job directory")
    command.add_argument("--config",help="Operator provider/cache/search configuration JSON")
    command.add_argument("--online",action="store_true",help="Download public flight and terrain data. Each day of flights takes about 5 GB of disk space, and its first search can take an hour")
    command.add_argument("--max-runtime",type=positive_runtime,default=MAX_RUNTIME_S,help=f"Time limit in seconds (default: {MAX_RUNTIME_S}). A stopped job can be continued with: dopplergeist resume JOB_ID")


def requested_time_window(args, parser, saved=None):
    """Return the given recording time. Options left out keep the saved start and source."""
    if args.start_utc is None:
        for option,value in (("--time-source",args.time_source),("--end-utc",args.end_utc)):
            if value is not None and not saved:
                parser.error(f"{option} requires --start-utc")
        if args.end_utc is None and args.time_source is None:
            return None
        window=dict(saved,source="user")
        if args.end_utc is not None:
            window["end_utc"]=args.end_utc
    else:
        window={"start_utc":args.start_utc,"source":"user",
                "end_utc":args.start_utc if args.end_utc is None else args.end_utc}
        if args.end_utc is None:
            print(f"Taking {args.start_utc} as the exact recording start. Add --end-utc to give a range.",file=sys.stderr)
    if args.time_source:
        window["source_detail"]=args.time_source
    return window


def warn_without_flight_data(config, window):
    if window and not config.get("flight_indexes") and not config.get("cache_root"):
        print("No flight data source is set, so the curves are measured but no location is searched. "
              "Add --online to download public data, or --config for your own.",file=sys.stderr)


def requested_area(args, saved):
    """Apply --country and --bounds to a saved search area."""
    from .geography import profile_for_search
    area=saved
    if args.country is not None:
        profile=profile_for_search({"country":args.country})
        area={"country":profile.country,"coverage":profile.coverage}
    if args.bounds is not None:
        area=dict(area,bounds_wsen=args.bounds)
    return area


def add_json_argument(command):
    command.add_argument("--json",action="store_true",
                         help="Print the complete result as JSON; this is the default when the output is not a terminal")


STAGE_TEXT={"queued":"Waiting for earlier jobs","intake":"Reading the audio","discovery":"Finding curves",
            "review":"Measuring reviewed curves","acquisition":"Loading flight data","search":"Searching the area",
            "refinement":"Refining the best places","decision":"Checking the result"}


def progress_reporter():
    """Return a callback that shows a job's progress on stderr.

    A terminal gets one line that is updated in place. A log gets a line for
    each new stage, and every 30 seconds while the message changes.
    """
    started=time.monotonic()
    shown={"stage":None,"text":None,"time":started}
    live=sys.stderr.isatty()

    def report(value):
        if value["status"] not in {"queued","running"}:
            if live and shown["text"]:
                print("\r\x1b[K",end="",file=sys.stderr,flush=True)
                shown["text"]=None
            return
        now=time.monotonic()
        elapsed=value.get("elapsed_seconds",now-started)
        stage=value.get("stage") or value["status"]
        text=value.get("message") or STAGE_TEXT.get(stage,stage)
        if value["status"]=="running" and value.get("progress") is not None:
            text=f"{value['progress']:4.0%}  {text}"
        if live:
            line=f"[{elapsed:4.0f} s] {text}"
            print("\r\x1b[K"+line[:shutil.get_terminal_size().columns-1],end="",file=sys.stderr,flush=True)
        elif text!=shown["text"] and (value.get("stage")!=shown["stage"] or now-shown["time"]>=30):
            print(f"[{elapsed:4.0f} s] {text}",file=sys.stderr,flush=True)
            shown["time"]=now
        else:
            return
        shown.update(stage=value.get("stage"),text=text)
    return report


def search_counter(directory):
    """Return a callback that prints the counts of a job's saved search files on stderr."""
    previous_count=previous_time=previous_fine_support_count=previous_split_count=None

    def report(value):
        nonlocal previous_count,previous_time,previous_fine_support_count,previous_split_count
        search=directory/"search"
        tiles=[path for path in search.glob("tile-*.json") if not path.name.endswith(".error.json")]
        fine_files=[path for path in search.glob("fine-tile-*.json")
                    if not path.name.endswith(".error.json")]
        split_count=sum(1 for _ in search.glob("split-*.json"))
        support_files=list((search/"support").glob("*.json"))
        fine_support_files=[path for path in support_files if path.name.startswith("fine-")]
        fine_support_count=len(fine_support_files)
        count=len(tiles)+len(fine_files)
        wall_now=time.time()
        progress=value.get("progress")
        result_age=max(0.0,wall_now-(directory/"result.json").stat().st_mtime)
        age_text=lambda seconds: f"{seconds:.0f}s" if seconds<60 else f"{seconds/60:.1f}m"
        progress_stale=value.get("progress_stale", False)
        if progress_stale:
            progress_text=f", overall progress hidden (last update {age_text(result_age)} ago)"
        else:
            progress_text=(f", overall progress {progress:.1%}"
                           if isinstance(progress,(int,float)) and math.isfinite(progress) else "")
        stage_message=value.get("message")
        activity_text=(f", {stage_message}"
                       if value.get("stage") in {"intake", "discovery", "acquisition", "search", "refinement", "decision"}
                       and isinstance(stage_message,str) else "")
        now=time.monotonic()
        rate=""
        if previous_count is not None and count >= previous_count and now > previous_time:
            rate=f", file-count rate {(count-previous_count)*60/(now-previous_time):.1f} files/min"
        split_rate=""
        if previous_split_count is not None and split_count >= previous_split_count and now > previous_time:
            split_rate=(f", coarse split-marker rate "
                        f"{(split_count-previous_split_count)*60/(now-previous_time):.1f} markers/min")
        fine_support_rate=""
        if (previous_fine_support_count is not None
                and fine_support_count >= previous_fine_support_count and now > previous_time):
            fine_support_rate=(f", fine support record rate "
                               f"{(fine_support_count-previous_fine_support_count)*60/(now-previous_time):.1f} records/min")
        search_files=tiles+fine_files
        # Support diagnostics, worker ledgers and retention writes show
        # activity, not completed payloads. Keep them outside the count and rate.
        activity_files=(search_files+support_files
                        +list((search/".tile-workers").glob("*.sqlite*"))
                        +[search/"retention.sqlite", search/"retention.sqlite-wal"])
        modified={}
        for path in activity_files:
            try:
                modified[path]=path.stat().st_mtime
            except FileNotFoundError:
                # A WAL can disappear during a normal SQLite checkpoint.
                continue
        latest=max((modified[path] for path in search_files if path in modified),default=None)
        file_age=(f", newest matching file modified {age_text(max(0.0,wall_now-latest))} ago"
                  if latest is not None else "")
        latest_fine_support=max((modified[path] for path in fine_support_files if path in modified),
                                default=None)
        fine_support_age=(f", newest fine support record modified "
                          f"{age_text(max(0.0,wall_now-latest_fine_support))} ago"
                          if latest_fine_support is not None else "")
        activity=max(modified,key=modified.get,default=None)
        activity_age=(f", newest search write {age_text(max(0.0,wall_now-modified[activity]))} ago "
                      f"({activity.relative_to(search)}; unverified file activity)"
                      if activity is not None else "")
        print(f"{value['status']} ({value.get('stage', 'no stage')}{progress_text}{activity_text}): "
              f"{count} search files observed (unverified: {len(tiles)} coarse, "
              f"{len(fine_files)} fine, {split_count} coarse split markers){rate}{split_rate}{file_age}, "
              f"{fine_support_count} fine support records observed (unverified)"
              f"{fine_support_rate}{fine_support_age}{activity_age}, "
              f"status updated {age_text(result_age)} ago",file=sys.stderr,flush=True)
        previous_count,previous_time,previous_fine_support_count,previous_split_count=(
            count,now,fine_support_count,split_count)
    return report


def finish_job(manager, job_id, args):
    from .job_summary import input_info
    note=input_info(Path(args.jobs)/job_id).get("note")
    if note:
        print(note,file=sys.stderr,flush=True)
    print(f"Job {job_id} started. Monitor: dopplergeist job {job_id} "
          f"--jobs {shlex.quote(str(args.jobs))} --watch",file=sys.stderr,flush=True)
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    for name in ("SIGTERM","SIGHUP"):
        # nohup ignores SIGHUP; keep it that way.
        number=getattr(signal,name,None)
        if number is not None and signal.getsignal(number)==signal.SIG_DFL:
            signal.signal(number,interrupt)
    try:
        result=manager.wait(job_id,on_status=progress_reporter())
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        manager.close()
        option="" if str(args.jobs)=="jobs" else f" --jobs {shlex.quote(str(args.jobs))}"
        measured=any((Path(args.jobs)/job_id/name).exists() for name in ("resume.json","reviewed-events"))
        with suppress(OSError):  # The terminal can be gone.
            print(f"\nStopped. Continue with: dopplergeist resume {job_id}{option}" if measured else
                  f"\nStopped before the curves were measured. Start again with: dopplergeist search {job_id}{option}",
                  file=sys.stderr,flush=True)
        raise SystemExit(130) from None
    print_terminal_result(result,args)


def print_result(result, args):
    from .job_summary import input_info, result_lines
    if args.json or not sys.stdout.isatty():
        print(json.dumps(result, indent=2))
    else:
        saved=input_info(Path(args.jobs)/result["job_id"])
        print("\n".join(result_lines(result,filename=saved.get("filename"),jobs=args.jobs)))


def print_terminal_result(result, args):
    print_result(result, args)
    if result.get("status") == "failed":
        raise SystemExit(1)
    if result.get("status") == "cancelled":
        raise SystemExit(130)


def main():
    try:
        run_command()
        sys.stdout.flush()
    except BrokenPipeError:
        # The reader, for example head, has enough. Python must not fail again when it flushes.
        os.dup2(os.open(os.devnull,os.O_WRONLY),sys.stdout.fileno())
        raise SystemExit(1) from None


def run_command():
    parser=argparse.ArgumentParser(description="Aircraft acoustic geolocation research pipeline")
    try:
        installed_version=version("dopplergeist")
    except PackageNotFoundError:
        installed_version="development"
    parser.add_argument("--version",action="version",version=f"%(prog)s {installed_version}")
    sub=parser.add_subparsers(dest="command",required=True)
    run=sub.add_parser("run",help="Measure events, filter geometry, rank and refine locations")
    run.add_argument("config")
    run.add_argument("--output",required=True)
    run.add_argument("--types",metavar="FILE",help="Aircraft types to use instead of the configured table, "
        "for example icao_aircraft_types.json")
    measure=sub.add_parser("measure",help="Measure one Doppler event without locating it")
    measure.add_argument("audio")
    measure.add_argument("--start",type=float,required=True)
    measure.add_argument("--end",type=float,required=True)
    measure.add_argument("--band",type=float,nargs=2,required=True)
    measure.add_argument("--output",required=True)
    discover=sub.add_parser("discover",help="Scan a complete recording for acoustic event proposals")
    discover.add_argument("audio")
    discover.add_argument("--output",required=True,help="New directory for the scan and diagnostics")
    discover.add_argument("--plot-summary",action="store_true",help="Render a recording-level ridge overview")
    discover.add_argument("--plot-event-details",action="store_true",help="Render a spectrogram for each proposal")
    add_json_argument(discover)
    analyze=sub.add_parser("analyze",help="Automatically locate aircraft audio, or explain insufficient evidence")
    analyze.add_argument("audio")
    add_search_arguments(analyze)
    add_json_argument(analyze)
    analyze.add_argument("--plot-event-details",action="store_true",
                         help="Also save a spectrogram image for every measured curve; the browser draws them on demand")
    analyze.add_argument("--max-upload-mb",type=positive_int,default=100,help="Maximum recording size in MiB (default: 100)")
    search=sub.add_parser("search",help="Search a saved analysis again with another recording time or area",
                          description="Search a stopped job's recording again without repeating the audio analysis. "
                                      "A new job is created and the original is kept. Omitted options keep the "
                                      "saved time, area and operator configuration. If this version cannot use "
                                      "the saved audio analysis, the recording is measured again.")
    search.add_argument("job_id",type=job_identifier)
    add_search_arguments(search)
    search.add_argument("--server-url",help="Base URL of the running service that manages this job")
    add_json_argument(search)
    listing=sub.add_parser("jobs",help="List saved analyses, newest first")
    listing.add_argument("--jobs",default="jobs",help="Persistent job directory")
    listing.add_argument("--limit",type=positive_int,default=20,help="Number of jobs to show (default: 20)")
    add_json_argument(listing)
    serve=sub.add_parser("serve",help="Launch the local MP3 upload interface and job API")
    serve.add_argument("--jobs",default="jobs")
    serve.add_argument("--config",help="Operator provider/cache/search configuration JSON")
    serve.add_argument("--online",action="store_true",help="Download public flight and terrain data. Each day of flights takes about 5 GB of disk space, and its first search can take an hour")
    serve.add_argument("--host",choices=("127.0.0.1", "localhost", "0.0.0.0"),default="127.0.0.1",
                       help="Bind address; use 0.0.0.0 inside a container with a loopback-published port")
    serve.add_argument("--port",type=listen_port,default=8765)
    serve.add_argument("--max-runtime",type=positive_runtime,default=MAX_RUNTIME_S,
                       help=f"Time limit of each job in seconds (default: {MAX_RUNTIME_S})")
    serve.add_argument("--max-upload-mb",type=positive_int,default=100)
    job=sub.add_parser("job",help="Read a persisted job result without rerunning it")
    job.add_argument("job_id",type=job_identifier)
    job.add_argument("--jobs",default="jobs")
    job.add_argument("--watch",action="store_true",help="Watch local checkpoints until the job stops")
    job.add_argument("--interval",type=positive_runtime,default=10,help="Watch interval in seconds")
    job.add_argument("--counters",action="store_true",help="With --watch, print the counts of the saved search files instead")
    add_json_argument(job)
    cancel=sub.add_parser("cancel",help="Request cancellation of a managed job")
    cancel.add_argument("job_id",type=job_identifier)
    cancel_target=cancel.add_mutually_exclusive_group()
    cancel_target.add_argument("--server-url",default="http://127.0.0.1:8765",
                               help="Base URL of the service managing this job")
    cancel_target.add_argument("--jobs",help="Persistent job directory for cooperative cancellation")
    delete=sub.add_parser("delete",help="Delete a saved job with its recording and results")
    delete.add_argument("job_id",type=job_identifier)
    delete.add_argument("--jobs",default="jobs",help="Persistent job directory")
    delete.add_argument("--yes",action="store_true",help="Delete without asking")
    resume=sub.add_parser("resume",help="Resume a stopped job after completed audio discovery")
    resume.add_argument("job_id",type=job_identifier)
    resume.add_argument("--jobs",default="jobs")
    resume.add_argument("--server-url",help="Base URL of the service managing this job")
    resume.add_argument("--max-runtime",type=positive_runtime,default=MAX_RUNTIME_S,
                        help=f"Time limit in seconds (default: {MAX_RUNTIME_S})")
    add_json_argument(resume)
    args=parser.parse_args()
    if "job_id" in args:
        complete_job_id(args,parser)
    if args.command in {"analyze", "search", "serve"}:
        try:
            config=operator_config(args.config,args.online)
        except (OSError, ValueError) as exc:
            parser.error(f"Invalid operator configuration: {exc}")
    if args.command=="run":
        from .pipeline import run
        try:
            run(args.config,args.output,type_database=args.types)
        except KeyError as exc:
            parser.error(f"The configuration has no setting {exc}")
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(f"Could not complete the run: {exc}")
    elif args.command=="measure":
        from .audio import measure
        if not Path(args.audio).is_file():
            parser.error(f"Audio file is unavailable or not a regular file: {args.audio}")
        try:
            result=measure(args.audio,{"start_s":args.start,"end_s":args.end,"band_hz":args.band},args.output)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(f"Could not measure this event: {exc}")
        print(json.dumps(result[-1],indent=2))
    elif args.command=="discover":
        from .intake import intake_pair
        from .discovery import discover_events
        output=Path(args.output)
        created=False
        try:
            output.mkdir(parents=True,exist_ok=False)
            created=True
            recording,high_rate=intake_pair(args.audio,output/"intake",output/"discovery/intake_high")
            events=discover_events(recording,output_dir=output/"discovery",auxiliary=high_rate,
                                   plot_summary=args.plot_summary,plot_event_details=args.plot_event_details)
            summary={"recording":recording.metadata,"time_status":recording.time_status,
                     "events_found":len(events),
                     "groups_found":len({event.get("harmonic_group_id") or event["event_id"] for event in events}),
                     "scope":"Acoustic proposals only; aircraft identity and location are not established"}
            (output/"summary.json").write_text(json.dumps(summary,indent=2,allow_nan=False)+"\n")
            picture=output/"discovery/discovery.png"
            if args.json or not sys.stdout.isatty():
                print(json.dumps(summary,indent=2))
                if picture.is_file():
                    print(f"Picture of the curves: {picture}",file=sys.stderr)
            else:
                from .job_summary import duration_text
                print(f"Recording: {duration_text(recording.metadata['duration_s'])}")
                print(f"Curves: {summary['events_found']} in {summary['groups_found']} group"
                      f"{'' if summary['groups_found']==1 else 's'}")
                if picture.is_file():
                    print(f"Picture of the curves: {picture}")
                print(f"All data: {output/'discovery/discovery.json'}")
        except FileExistsError:
            parser.error(f"Could not complete discovery: {output} already exists. Choose another folder with --output.")
        except (OSError, ValueError) as exc:
            if created:  # The corrected command must be able to use this name.
                shutil.rmtree(output,ignore_errors=True)
            parser.error(f"Could not complete discovery: {exc}")
    elif args.command=="serve":
        from .service import serve
        try:
            serve(args.jobs,config,host=args.host,port=args.port,max_runtime_s=args.max_runtime,
                  max_upload_bytes=args.max_upload_mb*1024*1024)
        except (OSError, ValueError, OverflowError) as exc:
            if getattr(exc,"errno",None)==errno.EADDRINUSE:
                parser.error(f"Could not start local service: port {args.port} is already in use, perhaps by another "
                             "DOPPLERGEIST service. Choose another one with --port")
            parser.error(f"Could not start local service: {exc}")
    elif args.command=="analyze":
        if args.plot_event_details:
            config["plot_event_details"]=True
        from .jobs import JobManager
        from .contracts import validate_request
        audio=Path(args.audio)
        if not audio.is_file():
            parser.error(f"Audio file is unavailable or not a regular file: {audio}")
        try:
            audio_size=audio.stat().st_size
        except OSError as exc:
            parser.error(f"Could not read recording: {exc}")
        if audio_size > args.max_upload_mb*1024*1024:
            parser.error(f"Recording exceeds the {args.max_upload_mb} MiB limit; increase --max-upload-mb")
        window=requested_time_window(args,parser)
        request={"schema_version":1,"search":requested_area(args,{"coverage":"conus"})}
        if window:
            request["time_window"]=window
        try:
            validate_request(dict(request, audio_path=str(audio)))
        except (OverflowError, ValueError) as exc:
            parser.error(str(exc))
        try:
            manager=JobManager(args.jobs,config,max_runtime_s=args.max_runtime,
                               max_upload_bytes=args.max_upload_mb*1024*1024)
        except (OSError, ValueError, OverflowError) as exc:
            parser.error(f"Could not open job store: {exc}")
        try:
            try:
                with audio.open("rb") as source:
                    queued=manager.submit(request,source,audio_size,suffix=audio.suffix,filename=audio.name)
            except (OSError, ValueError, OverflowError) as exc:
                parser.error(f"Could not submit recording: {exc}")
            warn_without_flight_data(config,window)
            finish_job(manager,queued["job_id"],args)
        finally:
            manager.close()
    elif args.command=="search":
        from .jobs import JobManager, read_json
        directory=Path(args.jobs)/args.job_id
        try:
            saved,saved_result=(read_json(directory/name) for name in ("request.json","result.json"))
            config=operator_config(args.config,args.online,read_json(directory/"operator.json"))
        except (OSError, ValueError) as exc:
            parser.error(f"Could not read job {args.job_id}: {exc}")
        window=requested_time_window(args,parser,saved.get("time_window"))
        if (not window and not saved.get("time_window") and not args.config
                and saved_result.get("status")=="needs_input"):
            parser.error("This job has no recording time, so there is nothing to search. Add --start-utc and --end-utc.")
        changes={"search":requested_area(args,saved["search"])}
        if window:
            changes["time_window"]=window
        if args.server_url:
            if args.config or args.online:
                parser.error("The running service uses its own configuration; --config and --online cannot be combined with --server-url")
            print(json.dumps(post_job_action(args.server_url,args.job_id,"search",parser,changes),indent=2))
            return
        try:
            # The saved upload already passed the limit it was submitted with.
            manager=JobManager(args.jobs,config,max_runtime_s=args.max_runtime,max_upload_bytes=sys.maxsize)
        except (OSError, ValueError) as exc:
            parser.error(f"Could not open job store: {exc}. If the web interface is running, add --server-url http://127.0.0.1:8765")
        try:
            try:
                queued=manager.search_again(args.job_id,**changes)
            except (KeyError, OSError, OverflowError, ValueError) as exc:
                parser.error(f"Could not search job {args.job_id} again: {exc}")
            finish_job(manager,queued["job_id"],args)
        finally:
            manager.close()
    elif args.command=="jobs":
        from .job_summary import job_table, list_jobs
        from .jobs import show_interruption
        listed=[show_interruption(args.jobs,value) for value in list_jobs(args.jobs,args.limit)]
        if args.json or not sys.stdout.isatty():
            print(json.dumps({"jobs":listed},indent=2))
        else:
            print("\n".join(job_table(listed)) if listed else f"No saved jobs in {Path(args.jobs).resolve()}")
    elif args.command=="job":
        from .jobs import read_json, show_interruption, status_for_display
        directory=Path(args.jobs)/args.job_id
        report=search_counter(directory) if args.counters else progress_reporter()
        try:
            while True:
                try:
                    value = show_interruption(args.jobs, status_for_display(
                        directory, read_json(directory/"result.json")))
                except (OSError, ValueError) as exc:
                    parser.error(f"Could not read job {args.job_id}: {exc}")
                if not args.watch:
                    break
                report(value)
                if value["status"] in {"needs_input", "succeeded", "inconclusive", "failed", "cancelled"}:
                    break
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("Stopped watching; the job continues.",file=sys.stderr)
            raise SystemExit(130)
        (print_terminal_result if args.watch else print_result)(value,args)
    elif args.command=="cancel":
        if args.jobs is not None:
            from .jobs import request_local_cancel
            try:
                value=request_local_cancel(args.jobs,args.job_id)
            except (KeyError,OSError,ValueError) as exc:
                parser.error(f"Could not request cancellation for job {args.job_id}: {exc}")
        else:
            value=post_job_action(args.server_url,args.job_id,"cancel",parser)
        print(json.dumps(value,indent=2))
    elif args.command=="delete":
        from .job_summary import describe_job, job_table
        from .jobs import JobManager
        directory=Path(args.jobs)/args.job_id
        if not args.yes:
            print("\n".join(job_table([describe_job(directory)])))
            try:
                answer=input("Delete this job with its recording, results and reviews? This cannot be undone. [y/N] ")
            except EOFError:
                parser.error("Nothing was deleted. Add --yes to delete without a question.")
            if answer.strip().lower() not in {"y","yes"}:
                print("Nothing was deleted.")
                return
        try:
            manager=JobManager(args.jobs)
            try:
                manager.delete(args.job_id)
            finally:
                manager.close()
        except (KeyError,OSError,ValueError) as exc:
            parser.error(f"Could not delete job {args.job_id}: {exc}")
        print(f"Deleted job {args.job_id}")
    elif args.command=="resume":
        if args.server_url:
            value=post_job_action(args.server_url,args.job_id,"resume",parser)
            print(json.dumps(value,indent=2))
            return
        from .jobs import JobManager
        try:
            manager=JobManager(args.jobs,max_runtime_s=args.max_runtime)
        except (OSError, ValueError) as exc:
            parser.error(f"Could not open job store: {exc}")
        try:
            manager.resume(args.job_id)
            finish_job(manager,args.job_id,args)
        except (KeyError, OSError, OverflowError, ValueError) as exc:
            parser.error(f"Could not resume job {args.job_id}: {exc}")
        finally:
            manager.close()


if __name__=="__main__":
    main()
