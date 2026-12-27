project(
  'ready2rip',
  'c',
  version: '0.7.1',
  meson_version: '>= 1.0.0',
  default_options: ['warning_level=2', 'prefix=/usr'],
)

python = import('python')
gnome = import('gnome')
i18n = import('i18n')

py_installation = python.find_installation('python3')

# Application identity
APPLICATION_ID = 'io.github.gnostiko.ready2rip'
APPLICATION_NAME = 'Ready to Rip'
APPLICATION_VERSION = meson.project_version()
GETTEXT_PACKAGE = meson.project_name()
PACKAGE_URL = 'https://github.com/gnostiko/ready2rip'
BUGTRACKER_URL = 'https://github.com/gnostiko/ready2rip/issues'

prefix = get_option('prefix')
bindir = prefix / get_option('bindir')
datadir = prefix / get_option('datadir')
pkgdatadir = datadir / meson.project_name()
localedir = prefix / get_option('localedir')

conf = configuration_data()
conf.set('APPLICATION_ID', APPLICATION_ID)
conf.set('APPLICATION_NAME', APPLICATION_NAME)
conf.set('APPLICATION_VERSION', APPLICATION_VERSION)
conf.set('GETTEXT_PACKAGE', GETTEXT_PACKAGE)
conf.set('LOCALEDIR', localedir)
conf.set('PKGDATADIR', pkgdatadir)
conf.set('PYTHON', py_installation.full_path())
conf.set('PACKAGE_URL', PACKAGE_URL)
conf.set('BUGTRACKER_URL', BUGTRACKER_URL)

subdir('data')
subdir('src')
subdir('po')

# Uninstalled run: meson compile -C build run
# (or ./run from the source tree — no Meson required)
run_env = environment()
run_env.prepend('PYTHONPATH', meson.project_source_root() / 'src')
run_env.set('GSETTINGS_SCHEMA_DIR', meson.project_build_root() / 'data')
meson.add_devenv(run_env)

run_target(
  'run',
  command: [py_installation, '-m', 'ready2rip.main'],
  env: run_env,
)

gnome.post_install(
  glib_compile_schemas: true,
  gtk_update_icon_cache: true,
  update_desktop_database: true,
)

# Pre-compile the installed package so the first launch does not write bytecode.
meson.add_install_script(
  py_installation,
  '-c',
  '''
import compileall
import os
import sys

target = os.path.join(
    os.environ['MESON_INSTALL_DESTDIR_PREFIX'],
    '@0@',
)
ok = compileall.compile_dir(
    target,
    ddir='@1@',
    force=True,
    quiet=1,
)
sys.exit(0 if ok else 1)
'''.format(
    get_option('datadir') / meson.project_name() / 'ready2rip',
    pkgdatadir / 'ready2rip',
  ),
)

