"""Prepare the SHA-1-pinned vanilla inputs for Horizon on the private runner."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time


def main(horizon, minecraft, server_jar):
    sys.path.insert(0, str(horizon / 'tools'))
    import lab

    def fetch(url, checksum, path):
        for attempt in range(3):
            try:
                return lab.download(url, path, checksum)
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)

    checksum = json.loads((horizon / 'research-lock.json').read_bytes())['minecraft']['manifest_sha1']
    path = minecraft / 'versions' / '26.3'
    version = json.loads(fetch(f'https://piston-meta.mojang.com/v1/packages/{checksum}/26.3.json',
                               checksum, path / '26.3.json').read_bytes())
    client = version['downloads']['client']
    server = version['downloads']['server']
    tasks = [(client['url'], client['sha1'], path / '26.3.jar'),
             (server['url'], server['sha1'], server_jar)]
    for row in version['libraries']:
        artifact = row.get('downloads', {}).get('artifact')
        if artifact and lab.library_allowed(row):
            tasks.append((artifact['url'], artifact['sha1'], minecraft / 'libraries' / artifact['path']))
    asset = version['assetIndex']
    path = minecraft / 'assets' / 'indexes' / f"{asset['id']}.json"
    index = json.loads(fetch(asset['url'], asset['sha1'], path).read_bytes())
    for value in {entry['hash'] for entry in index['objects'].values()}:
        relative = f'{value[:2]}/{value}'
        tasks.append((f'https://resources.download.minecraft.net/{relative}', value,
                      minecraft / 'assets' / 'objects' / relative))
    with ThreadPoolExecutor(max_workers=12) as jobs:
        for result in jobs.map(lambda task: fetch(*task), tasks):
            pass


if __name__ == '__main__':
    main(*(Path(arg).resolve() for arg in sys.argv[1:]))
