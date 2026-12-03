#!/usr/bin/env python3
'''Environmental footprint tests.

Run Batsim with --environmental-footprint-dynamic and verify that
*_environmental_footprint.csv uses the job/pstate-triggered, per-component schema:
  - Has a "zone" column.
  - event_type values are single chars 's' (job start), 'e' (job end),
    or 'p' (pstate change) — mirroring EnergyConsumptionTracer.
  - One row per zone per job/pstate event, NOT per environmental-trace update.
  - Per-component footprint columns: operational/embodied for carbon
    and onsite/offsite/embodied for water.
  - Total fields are operational + embodied; embodied values start from
    the platform and only grow on hardware replacement rows of the trace.
'''
import json
import os
import subprocess
import time
import pandas as pd
import pytest
from helper import create_dir_rec_if_needed

SCRIPT_DIR        = os.path.dirname(os.path.realpath(__file__))
BATSIM_DIR        = os.path.realpath(os.path.join(SCRIPT_DIR, '..'))
CARBON_PLATFORM   = os.path.join(BATSIM_DIR, 'platforms', 'carbon_footprint_platform_homogeneous.xml')
TWO_HOST_PLATFORM = os.path.join(BATSIM_DIR, 'platforms', 'env_footprint_two_hosts.xml')
ENV_TRACE         = os.path.join(BATSIM_DIR, 'events',    'test_env_trace.csv')
WORKLOAD          = os.path.join(BATSIM_DIR, 'workloads',  'test_delays.json')

SIMULATION_TIMEOUT = 60   # seconds

EXPECTED_COLUMNS = [
    'time', 'zone', 'event_type',
    'carbon_operational(gCO2e)', 'carbon_embodied(gCO2e)', 'carbon_total(gCO2e)',
    'water_onsite(L)', 'water_offsite(L)', 'water_embodied(L)', 'water_total(L)',
]

EMBODIED_CARBON_PER_HOST = 100.0
EMBODIED_WATER_PER_HOST = 10.0
ZONE_HOST_COUNT = 5
COMPUTE_HOST_COUNT = 4


def _kill_proc(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass


def _run_sim(test_name, port, platform=CARBON_PLATFORM, env_trace=ENV_TRACE):
    '''Launch batsim + batsched for the environmental-footprint test and return output_dir.

    Subprocesses are always killed on exit (success, failure, or timeout) so a failing
    test never leaks daemons that would corrupt subsequent tests on the same machine.
    '''
    output_dir = os.path.abspath(f'test-out/{test_name}')
    create_dir_rec_if_needed(output_dir)
    export_prefix = os.path.join(output_dir, 'batres')
    socket = f'tcp://localhost:{port}'

    batsim_cmd = [
        'batsim',
        '-p', platform,
        '-w', WORKLOAD,
        '--energy',
        '--environmental-footprint-dynamic', env_trace,
        '-e', export_prefix,
        '-s', socket,
    ]
    batsched_cmd = ['batsched', '-v', 'fcfs_fast', '-s', socket]

    batsim_log  = open(os.path.join(output_dir, 'batsim.log'),  'w')
    batsched_log = open(os.path.join(output_dir, 'batsched.log'), 'w')

    batsim_proc = None
    batsched_proc = None
    try:
        batsim_proc = subprocess.Popen(batsim_cmd, stdout=batsim_log, stderr=subprocess.STDOUT)
        time.sleep(3)
        assert batsim_proc.poll() is None, 'Batsim failed to start'

        batsched_proc = subprocess.Popen(batsched_cmd, stdout=batsched_log, stderr=subprocess.STDOUT)
        time.sleep(1)
        batsched_rc = batsched_proc.poll()
        assert batsched_rc in (None, 0), f'Batsched failed to start (rc={batsched_rc})'

        deadline = time.time() + SIMULATION_TIMEOUT
        while time.time() < deadline:
            if batsim_proc.poll() is not None and batsched_proc.poll() is not None:
                break
            time.sleep(0.5)
        else:
            raise TimeoutError(f'Simulation timed out after {SIMULATION_TIMEOUT}s')

        assert batsim_proc.returncode == 0,   f'Batsim exited with rc={batsim_proc.returncode}'
        assert batsched_proc.returncode == 0, f'Batsched exited with rc={batsched_proc.returncode}'
        return output_dir
    finally:
        _kill_proc(batsim_proc)
        _kill_proc(batsched_proc)
        batsim_log.close()
        batsched_log.close()


def _read_csv(output_dir):
    csv_path = os.path.join(output_dir, 'batres_environmental_footprint.csv')
    assert os.path.isfile(csv_path), f'Output file not found: {csv_path}'
    return pd.read_csv(csv_path), csv_path


def _read_schedule_csv(output_dir):
    csv_path = os.path.join(output_dir, 'batres_schedule.csv')
    assert os.path.isfile(csv_path), f'Output file not found: {csv_path}'
    return pd.read_csv(csv_path), csv_path


def _read_jobs_csv(output_dir):
    csv_path = os.path.join(output_dir, 'batres_jobs.csv')
    assert os.path.isfile(csv_path), f'Output file not found: {csv_path}'
    return pd.read_csv(csv_path), csv_path


def test_env_footprint_csv_schema():
    '''The carbon-footprint CSV must have the new per-component header and char event types.'''
    output_dir = _run_sim('env-footprint-schema', port=28000)
    df, _ = _read_csv(output_dir)

    assert list(df.columns) == EXPECTED_COLUMNS, \
        f'Header mismatch.\nExpected: {EXPECTED_COLUMNS}\nGot:      {list(df.columns)}'

    actual_types = set(df['event_type'].unique())
    allowed_types = {'s', 'e', 'p'}
    assert actual_types <= allowed_types, \
        f'Unexpected event_type values: {actual_types - allowed_types}'

    # At least job-start and job-end events must appear (the workload has jobs).
    assert {'s', 'e'} <= actual_types, \
        f'Expected at least start/end events, got: {actual_types}'


def test_env_footprint_zone_column_values():
    '''All CSV rows must reference zone "AS0" matching the platform.'''
    output_dir = _run_sim('env-footprint-zone', port=28002)
    df, _ = _read_csv(output_dir)

    zones = set(df['zone'].unique())
    assert zones == {'AS0'}, f'Expected only zone "AS0", got: {zones}'


def test_env_footprint_row_count_matches_jobs_and_pstates():
    '''CSV row count must equal (start+end per job + pstate changes) * #zones.'''
    output_dir = _run_sim('env-footprint-rows', port=28001)
    df, _ = _read_csv(output_dir)

    with open(WORKLOAD) as f:
        nb_jobs = len(json.load(f)['jobs'])

    nb_starts  = int((df['event_type'] == 's').sum())
    nb_ends    = int((df['event_type'] == 'e').sum())
    nb_pstates = int((df['event_type'] == 'p').sum())
    nb_zones   = df['zone'].nunique()

    # One start and one end row per job per zone.
    assert nb_starts == nb_jobs * nb_zones, \
        f'Expected {nb_jobs * nb_zones} start rows, got {nb_starts}'
    assert nb_ends == nb_jobs * nb_zones, \
        f'Expected {nb_jobs * nb_zones} end rows, got {nb_ends}'

    # Total rows == start + end + pstate rows (no other event types).
    assert len(df) == nb_starts + nb_ends + nb_pstates, \
        f'Row count {len(df)} != s({nb_starts}) + e({nb_ends}) + p({nb_pstates})'


def test_env_footprint_per_zone_cumulative_monotonic():
    '''Per-zone cumulative footprint columns must never decrease over time.'''
    output_dir = _run_sim('env-footprint-monotonic', port=28003)
    df, _ = _read_csv(output_dir)

    cumulative_cols = [
        'carbon_operational(gCO2e)', 'carbon_embodied(gCO2e)', 'carbon_total(gCO2e)',
        'water_onsite(L)', 'water_offsite(L)', 'water_embodied(L)', 'water_total(L)',
    ]

    for zone, group in df.groupby('zone'):
        group = group.sort_values('time').reset_index(drop=True)
        for col in cumulative_cols:
            diffs = group[col].diff().iloc[1:]
            # Allow tiny negative noise from long-double → double round-trip.
            assert (diffs >= -1e-6).all(), \
                f'Zone {zone}: column {col!r} decreased between rows.\n{group[["time","event_type",col]]}'


def test_env_footprint_components_and_totals():
    '''Embodied values come from the platform, and total fields are operational + embodied.'''
    output_dir = _run_sim('env-footprint-components', port=28004)
    df, _ = _read_csv(output_dir)

    tol = 1e-3
    carbon_diff = (df['carbon_total(gCO2e)']
                   - df['carbon_operational(gCO2e)']
                   - df['carbon_embodied(gCO2e)']).abs()
    assert (carbon_diff < tol).all(), \
        f'carbon_total is not operational + embodied (max diff: {carbon_diff.max()})'

    water_diff = (df['water_total(L)']
                  - df['water_onsite(L)']
                  - df['water_offsite(L)']
                  - df['water_embodied(L)']).abs()
    assert (water_diff < tol).all(), \
        f'water_total is not onsite + offsite + embodied (max diff: {water_diff.max()})'

    expected_zone_carbon = ZONE_HOST_COUNT * EMBODIED_CARBON_PER_HOST
    expected_zone_water = ZONE_HOST_COUNT * EMBODIED_WATER_PER_HOST
    assert ((df['carbon_embodied(gCO2e)'] - expected_zone_carbon).abs() < tol).all(), \
        'Zone embodied carbon must be complete and constant from the first event'
    assert ((df['water_embodied(L)'] - expected_zone_water).abs() < tol).all(), \
        'Zone embodied water must be complete and constant from the first event'

    first_row = df.loc[df['time'].idxmin()]
    assert first_row['time'] < 1e-3, f'Expected a near-zero first event, got {first_row["time"]}'
    assert abs(first_row['carbon_embodied(gCO2e)'] - expected_zone_carbon) < tol
    assert abs(first_row['water_embodied(L)'] - expected_zone_water) < tol
    assert abs(first_row['carbon_total(gCO2e)'] - first_row['carbon_operational(gCO2e)'] - expected_zone_carbon) < tol
    assert abs(first_row['water_total(L)'] - first_row['water_onsite(L)'] - first_row['water_offsite(L)'] - expected_zone_water) < tol

    schedule_df, _ = _read_schedule_csv(output_dir)
    assert len(schedule_df) == 1, f'Expected one schedule summary row, got {len(schedule_df)}'
    schedule = schedule_df.iloc[0]
    expected_compute_carbon = COMPUTE_HOST_COUNT * EMBODIED_CARBON_PER_HOST
    expected_compute_water = COMPUTE_HOST_COUNT * EMBODIED_WATER_PER_HOST
    assert abs(schedule['total_carbon_embodied'] - expected_compute_carbon) < tol
    assert abs(schedule['total_water_embodied'] - expected_compute_water) < tol
    assert abs(schedule['total_carbon_footprint'] - schedule['total_carbon_operational'] - schedule['total_carbon_embodied']) < tol
    assert abs(schedule['total_water_footprint'] - schedule['total_water_onsite'] - schedule['total_water_offsite']
               - schedule['total_water_embodied']) < tol

    jobs_df, _ = _read_jobs_csv(output_dir)
    assert ((jobs_df['consumed_carbon'] - 0.005).abs() < 1e-6).all(), \
        f'Per-job carbon must be operational-only:\n{jobs_df[["job_id", "consumed_carbon"]]}'
    assert ((jobs_df['consumed_water'] - 0.000125).abs() < 1e-6).all(), \
        f'Per-job water must be operational-only:\n{jobs_df[["job_id", "consumed_water"]]}'


# Hardware replacement: two compute hosts in one zone (plus the master host), see env_footprint_two_hosts.xml.

JOULES_PER_KWH = 3.6e6
JOB_ENERGY_KWH = 10 * 100 / JOULES_PER_KWH   # each delay job idles its host (100 W) for 10 s
TRACE_CARBON_INTENSITY = 60.0                # test_env_trace.csv values before t=100, when every job has ended
TRACE_WATER_INTENSITY = 1.5
REPLACED_HOST = 'host0'
REPLACEMENT_TIME = 5.0                        # no job starts or ends at t=5

FOOTPRINT_COLUMNS = [
    'carbon_operational(gCO2e)', 'carbon_embodied(gCO2e)', 'carbon_total(gCO2e)',
    'water_onsite(L)', 'water_offsite(L)', 'water_embodied(L)', 'water_total(L)',
]
SCHEDULE_FOOTPRINT_COLUMNS = [
    'total_carbon_operational', 'total_carbon_embodied', 'total_carbon_footprint',
    'total_water_onsite', 'total_water_offsite', 'total_water_embodied', 'total_water_footprint',
]
# Columns a replacement must raise, per resource: (zone CSV columns, schedule summary columns).
RAISED_BY_REPLACEMENT = {
    'carbon': (['carbon_embodied(gCO2e)', 'carbon_total(gCO2e)'], ['total_carbon_embodied', 'total_carbon_footprint']),
    'water':  (['water_embodied(L)', 'water_total(L)'],           ['total_water_embodied', 'total_water_footprint']),
}


def _write_trace_with_replacement(output_dir, resource, amount):
    '''Copy the intensity-only trace and append one hardware replacement row for REPLACED_HOST.'''
    trace_path = os.path.join(output_dir, 'env_trace_with_replacement.csv')
    with open(ENV_TRACE) as src, open(trace_path, 'w') as dst:
        dst.write(src.read().rstrip('\n') + '\n')
        dst.write(f'{REPLACEMENT_TIME},{REPLACED_HOST},additional_embodied_{resource},{amount}\n')
    return trace_path


@pytest.fixture(scope='module')
def two_host_baseline():
    '''Run the existing intensity-only trace on the two-host platform and return its output_dir.'''
    return _run_sim('env-footprint-two-hosts-baseline', port=28005, platform=TWO_HOST_PLATFORM)


def test_env_trace_zone_update_reaches_both_hosts(two_host_baseline):
    '''Each zone row of the trace must update both hosts of the zone.

    The hosts start with platform intensities of 10 and 1000 gCO2e/kWh; the trace sets the zone to 60.
    A host the update missed would give its jobs a footprint far from the trace value.'''
    jobs_df, _ = _read_jobs_csv(two_host_baseline)

    used_hosts = set(jobs_df['allocated_resources'].astype(str))
    assert used_hosts == {'0', '1'}, f'Both compute hosts must run jobs, got {used_hosts}'

    expected_carbon = JOB_ENERGY_KWH * TRACE_CARBON_INTENSITY
    expected_water = JOB_ENERGY_KWH * TRACE_WATER_INTENSITY
    assert ((jobs_df['consumed_carbon'] - expected_carbon).abs() < 1e-6).all(), \
        f'Expected {expected_carbon} gCO2e per job:\n{jobs_df[["job_id", "allocated_resources", "consumed_carbon"]]}'
    assert ((jobs_df['consumed_water'] - expected_water).abs() < 1e-6).all(), \
        f'Expected {expected_water} L per job:\n{jobs_df[["job_id", "allocated_resources", "consumed_water"]]}'


@pytest.mark.parametrize('resource, amount, port', [
    ('carbon', 20000.0, 28006),
    ('water', 500.0, 28007),
])
def test_env_trace_hardware_replacement(two_host_baseline, resource, amount, port):
    '''A replacement row raises embodied and total footprints by its amount, once, in both outputs.

    Everything else (operational values, the other resource, per-job values) must match the
    intensity-only run. The outputs are per zone and platform, not per host; with two hosts, a rise of
    exactly `amount` (not more) and unchanged per-job values show that the other host was not touched.'''
    test_name = f'env-footprint-replacement-{resource}'
    output_dir = os.path.abspath(f'test-out/{test_name}')
    create_dir_rec_if_needed(output_dir)
    trace = _write_trace_with_replacement(output_dir, resource, amount)
    replaced_dir = _run_sim(test_name, port=port, platform=TWO_HOST_PLATFORM, env_trace=trace)
    raised_zone_cols, raised_schedule_cols = RAISED_BY_REPLACEMENT[resource]
    tol = 1e-3

    base_df, _ = _read_csv(two_host_baseline)
    repl_df, _ = _read_csv(replaced_dir)
    assert base_df[['time', 'zone', 'event_type']].equals(repl_df[['time', 'zone', 'event_type']]), \
        'The replacement must not change the zone CSV events'
    after = repl_df['time'] > REPLACEMENT_TIME
    assert after.any() and (~after).any(), 'Expected zone rows both before and after the replacement'
    for col in FOOTPRINT_COLUMNS:
        expected_rise = after * amount if col in raised_zone_cols else 0.0
        error = (repl_df[col] - base_df[col] - expected_rise).abs()
        assert (error < tol).all(), \
            f'Zone column {col!r}: unexpected change after a {amount} {resource} replacement ' \
            f'(max error {error.max()})'

    base_schedule = _read_schedule_csv(two_host_baseline)[0].iloc[0]
    repl_schedule = _read_schedule_csv(replaced_dir)[0].iloc[0]
    for col in SCHEDULE_FOOTPRINT_COLUMNS:
        expected_rise = amount if col in raised_schedule_cols else 0.0
        assert abs(repl_schedule[col] - base_schedule[col] - expected_rise) < tol, \
            f'Schedule column {col!r}: expected a rise of {expected_rise}, ' \
            f'got {repl_schedule[col] - base_schedule[col]}'

    base_jobs = _read_jobs_csv(two_host_baseline)[0].sort_values('job_id').reset_index(drop=True)
    repl_jobs = _read_jobs_csv(replaced_dir)[0].sort_values('job_id').reset_index(drop=True)
    for col in ['consumed_carbon', 'consumed_water']:
        assert ((repl_jobs[col] - base_jobs[col]).abs() < 1e-9).all(), \
            f'Per-job {col} must not change with a hardware replacement'
