#!/usr/bin/env python3
"""Render the two-flyover search: both recorded passes, the flight paths and the best point.

With --site, also write the home page images and print the predicted curves as SVG points.
"""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
import numpy as np
from pyproj import Geod

from dopplergeist.geometry import ecef
from dopplergeist.matching import predict_fitted_ridge
from dopplergeist.tracks import load_tracks

# Extents of the two USGS NAIP exports, WGS84 west, south, east, north.
WIDE = (-73.625, 40.812, -73.435, 40.938)
ZOOM = (-73.5277, 40.8748, -73.5221, 40.8790)
# Listed position of the camera platform, https://app.osprey-watch.org/nest/3916. Not surveyed.
REFERENCE = (40.8766, -73.5247)
LABELS = [(-73.531, 40.8560), (-73.585, 40.8795)]  # Plane names on the map: longitude, latitude.
NAVY, INK, MUTED = '#0b1422', '#eef3fa', '#a9b6c8'
SMALL_LABELS = [(-73.565, 40.8475), (-73.594, 40.8795)]
PLANES = [('Pilatus PC-12', '#d9780f'), ('King Air 350', '#d55fa3')]
HEAT = LinearSegmentedColormap.from_list('heat', [NAVY, '#1c3f6e', '#5f9fd8', '#f2f8ff'])
SITE_HEAT = LinearSegmentedColormap.from_list('site', ['#11151e', '#5b3d53', '#d0683f', '#ffb873', '#fff0c8'])


def clock(seconds, _=None):
    return f'{int(seconds) // 60}:{int(seconds) % 60:02d}'


def aerial(ax, image, box):
    west, south, east, north = box
    ax.imshow(plt.imread(image), extent=[west, east, south, north], origin='upper', alpha=.8,
              aspect=1 / np.cos(np.deg2rad((south + north) / 2)))
    ax.set(xlim=(west, east), ylim=(south, north), xticks=[], yticks=[])


def scale_bar(ax, box, metres, label):
    lon, lat = box[0] + .04 * (box[2] - box[0]), box[1] + .05 * (box[3] - box[1])
    end = Geod(ellps='WGS84').fwd(lon, lat, 90, metres)[0]
    ax.plot([lon, end], [lat, lat], color='white', lw=3, solid_capstyle='butt')
    ax.text(lon, lat + .015 * (box[3] - box[1]), label, color='white', fontsize=11, va='bottom')


def draw_map(ax, args, report, passes, colors, inset, box=WIDE, labels=LABELS):
    best, config = report['best'], report['config']
    distance = Geod(ellps='WGS84').inv(best['lon'], best['lat'], REFERENCE[1], REFERENCE[0])[2]
    aerial(ax, args.wide_imagery, WIDE)
    ax.set(xlim=(box[0], box[2]), ylim=(box[1], box[3]))
    for (name, _), color, label, (_, track, _, heard) in zip(PLANES, colors, labels, passes):
        ax.plot(track.lon, track.lat, color=color, lw=1.6, alpha=.9)
        ax.plot(track.lon[heard], track.lat[heard], color=NAVY, lw=7.5, solid_capstyle='round')
        ax.plot(track.lon[heard], track.lat[heard], color=color, lw=5, solid_capstyle='round')
        ax.annotate(name, label, color=INK, fontsize=13, ha='center', va='center',
                    bbox={'facecolor': NAVY, 'edgecolor': color, 'boxstyle': 'round,pad=.35', 'lw': 1.6})
    west, south, east, north = config['grid']['bounds']
    ax.plot([west, east, east, west, west], [south, south, north, north, south], color='white', lw=1.4,
              dashes=(4, 3))
    ax.scatter(best['lon'], best['lat'], marker='*', s=420, color='#ffe14d', edgecolor=NAVY, lw=1.2, zorder=6)
    scale_bar(ax, box, 2000, '2 km')

    zoom = ax.inset_axes(inset)
    aerial(zoom, args.zoom_imagery, ZOOM)
    zoom.plot([best['lon'], REFERENCE[1]], [best['lat'], REFERENCE[0]], color='white', lw=1.6)
    zoom.scatter(REFERENCE[1], REFERENCE[0], s=120, facecolor='none', edgecolor='white', lw=2.6, zorder=5)
    zoom.scatter(best['lon'], best['lat'], marker='*', s=330, color='#ffe14d', edgecolor=NAVY, lw=1, zorder=6)
    zoom.text(.05, .94, f'{distance:.0f} m apart', transform=zoom.transAxes, fontsize=14, va='top')
    zoom.spines[:].set(color='white', linewidth=1.4)
    scale_bar(zoom, (ZOOM[0] + .0036, *ZOOM[1:]), 100, '100 m')


def write_site(args, report, passes):
    """Two bare spectrogram strips, the map, and each predicted curve in a 1000 x 300 box."""
    for i, (spec, _, model, _) in enumerate(passes):
        low, high = spec['frequency'][[0, -1]]
        fig = plt.figure(figsize=(16, 4.4))
        ax = fig.add_axes([0, 0, 1, 1])
        ax.pcolormesh(spec['time'], spec['frequency'], spec['contrast'], shading='auto', cmap=SITE_HEAT, vmin=.2, vmax=5)
        ax.set(xlim=spec['time'][[0, -1]], ylim=(low, high)); ax.axis('off')
        fig.savefig(args.site / f'oyster-bay-pass-{i + 1}.webp', dpi=100)
        plt.close(fig)
        t = np.linspace(*spec['time'][[0, -1]], 90)
        y = np.interp(t, spec['time'], model)
        points = ' '.join(f'{1000 * (a - t[0]) / (t[-1] - t[0]):.1f},{300 * (high - b) / (high - low):.1f}' for a, b in zip(t, y))
        print(f'pass {i + 1}: {t[0]:.0f}-{t[-1]:.0f} s, {low:.0f}-{high:.0f} Hz\n{points}')
    # Phones and tablets get a smaller drawing with relatively larger labels.
    for name, width, box, inset, labels in (
            ('oyster-bay-map', 13, (WIDE[0], 40.825, WIDE[2], 40.925), [.705, .02, .28, .405], LABELS),
            ('oyster-bay-map-small', 4.8, WIDE, [.555, .02, .43, .475], SMALL_LABELS)):
        shape = (box[3] - box[1]) / (box[2] - box[0]) / np.cos(np.deg2rad((box[1] + box[3]) / 2))
        fig = plt.figure(figsize=(width, width * shape))
        ax = fig.add_axes([0, 0, 1, 1])
        draw_map(ax, args, report, passes, ['#ffad77'] * 2, inset, box, labels)
        ax.spines[:].set_visible(False)
        for suffix, dpi in {13: (('', 140), ('-960', 960 / 13)), 4.8: (('', 200),)}[width]:
            fig.savefig(args.site / f'{name}{suffix}.webp', dpi=dpi)
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('run', 'wide_imagery', 'zoom_imagery', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--tracks', type=Path, help='flight file, if it moved since the run')
    parser.add_argument('--types', type=Path, help='aircraft type table, if it moved since the run')
    parser.add_argument('--site', type=Path, help='also write the home page images to this folder')
    args = parser.parse_args()
    report = json.loads((args.run / 'report.json').read_text())
    best, config = report['best'], report['config']
    start = best['recording_start_time_s']
    tracks = {t.id: t for t in load_tracks(args.tracks or report['imports'][0]['path'],
                                           max_gap_s=config['max_track_gap_s'], type_database=args.types,
                                           time_range=(start + 1500, start + 3700))[0]}
    distance = Geod(ellps='WGS84').inv(best['lon'], best['lat'], REFERENCE[1], REFERENCE[0])[2]

    plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 12, 'text.color': INK,
                         'axes.labelcolor': MUTED, 'xtick.color': MUTED, 'ytick.color': MUTED,
                         'axes.edgecolor': '#3a4a61'})
    fig = plt.figure(figsize=(16, 8.4), facecolor=NAVY)
    grid = fig.add_gridspec(2, 2, width_ratios=[1, 1.06], left=.05, right=.985, bottom=.08, top=.935,
                            wspace=.05, hspace=.36)
    wide = fig.add_subplot(grid[:, 1])
    wide.set_anchor('N')
    passes = []
    receiver = ecef(best['lat'], best['lon'], best['elev_m'])
    for i, (name, color) in enumerate(PLANES):
        spec = np.load(args.run / f'event-{i + 1}.npz')
        # A run on a cut track keeps the segment's aircraft; its number depends on the cut.
        aircraft = best['flight_ids'][i].split(':')[0]
        middle = start + spec['time'].mean()
        track = next(t for key, t in tracks.items()
                     if key.split(':')[0] == aircraft and t.time[0] <= middle <= t.time[-1])
        fit = dict(best.get('event_diagnostics', [{}, {}])[i], f0_hz=best['f0_hz'][i])
        model = predict_fitted_ridge(track, receiver, start + spec['time'], fit,
                                     config.get('sound_speed_mps', 343.0))
        ax = fig.add_subplot(grid[i, 0], facecolor=NAVY)
        ax.pcolormesh(spec['time'], spec['frequency'], spec['contrast'], shading='auto', cmap=HEAT,
                      vmin=.3, vmax=5, rasterized=True)
        ax.plot(spec['time'], model, color=color, lw=2.6, dashes=(5, 3.5))
        ax.set_title(f'{name}, {clock(config["events"][i]["start_s"])} into the recording', loc='left',
                     fontsize=15, pad=9)
        ax.text(.985, .93, 'bright: recorded sound\ndashed: predicted from the flight track',
                transform=ax.transAxes, ha='right', va='top', fontsize=11, color=INK, linespacing=1.5,
                bbox={'facecolor': NAVY, 'edgecolor': 'none', 'alpha': .8, 'pad': 5})
        ax.xaxis.set_major_formatter(clock)
        ax.xaxis.set_major_locator(matplotlib.ticker.MultipleLocator(30 if i == 0 else 15))
        ax.set_ylabel('Pitch (Hz)')
        ax.spines[['top', 'right']].set_visible(False)
        heard = (track.time >= start + spec['time'][0]) & (track.time <= start + spec['time'][-1])
        passes.append((spec, track, model, heard))
    ax.set_xlabel('Time in the recording')

    draw_map(wide, args, report, passes, [color for _, color in PLANES], [.655, .025, .33, .36])
    wide.set_title('Where the two passes agree', loc='left', fontsize=15, pad=9)
    fig.text(.985, .025, '★ best point    ○ listed camera position    ┄ search area    imagery: USGS / USDA NAIP',
             ha='right', fontsize=11, color=MUTED)
    fig.savefig(args.output, dpi=125, facecolor=NAVY)
    if args.site:
        write_site(args, report, passes)
    print(f'{args.output}: {distance:.2f} m from the listed position')


if __name__ == '__main__':
    main()
