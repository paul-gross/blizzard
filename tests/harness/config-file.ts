import fs from 'node:fs';
import path from 'node:path';

/**
 * A runtime root's config file under its Winter name and the deprecated Blizzard name, resolved as the daemons resolve
 * it: the legacy file while it alone exists, else the Winter one. Both present must hold the same bytes, else the read
 * throws naming both paths and never their contents.
 */
export interface ConfigFileName {
  name: string;
  legacy: string;
}

export const HUB_CONFIG_FILE: ConfigFileName = { name: 'winter-hub.toml', legacy: 'blizzard-hub.toml' };
export const HOST_CONFIG_FILE: ConfigFileName = { name: 'winter-host.toml', legacy: 'blizzard-host.toml' };

function isFile(file: string): boolean {
  return fs.statSync(file, { throwIfNoEntry: false })?.isFile() ?? false;
}

function conflict(first: string, second: string): Error {
  return new Error(`${first} and ${second} are both present and disagree; keep only ${first}`);
}

/** The file under `root` a daemon reads: absent both, the path a fresh `init` writes. */
export function configFile(root: string, file: ConfigFileName): string {
  const fresh = path.join(root, file.name);
  const old = path.join(root, file.legacy);
  if (!isFile(old)) return fresh;
  if (!isFile(fresh)) return old;
  if (!fs.readFileSync(fresh).equals(fs.readFileSync(old))) throw conflict(fresh, old);
  return fresh;
}

/** The file a write under `root` targets: the one present, or the Winter one when neither is; both present throws. */
export function writableConfigFile(root: string, file: ConfigFileName): string {
  const fresh = path.join(root, file.name);
  const old = path.join(root, file.legacy);
  if (isFile(fresh) && isFile(old)) throw conflict(fresh, old);
  return isFile(old) ? old : fresh;
}

/** Whether `root` holds the file under either name. */
export function hasConfigFile(root: string, file: ConfigFileName): boolean {
  return isFile(path.join(root, file.name)) || isFile(path.join(root, file.legacy));
}

export const hubConfigFile = (root: string): string => configFile(root, HUB_CONFIG_FILE);
export const hostConfigFile = (root: string): string => configFile(root, HOST_CONFIG_FILE);
export const writableHubConfigFile = (root: string): string => writableConfigFile(root, HUB_CONFIG_FILE);
export const writableHostConfigFile = (root: string): string => writableConfigFile(root, HOST_CONFIG_FILE);
