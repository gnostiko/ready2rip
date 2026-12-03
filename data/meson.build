desktop_file = configure_file(
  input: 'io.github.gnostiko.ready2rip.desktop.in',
  output: 'io.github.gnostiko.ready2rip.desktop',
  configuration: conf,
  install: true,
  install_dir: datadir / 'applications',
)

appstream_file = configure_file(
  input: 'io.github.gnostiko.ready2rip.metainfo.xml.in',
  output: 'io.github.gnostiko.ready2rip.metainfo.xml',
  configuration: conf,
  install: true,
  install_dir: datadir / 'metainfo',
)

# GResource bundle (metainfo for Adw.AboutDialog.new_from_appdata). Installed
# beside the Python package; ready2rip/resources.py registers it at startup.
gnome.compile_resources(
  'ready2rip',
  'io.github.gnostiko.ready2rip.gresource.xml',
  gresource_bundle: true,
  source_dir: meson.current_build_dir(),
  dependencies: appstream_file,
  install: true,
  install_dir: pkgdatadir,
)

# Application icons (optimized PNG sizes + compact scalable/symbolic SVGs).
icon_sizes = ['16x16', '24x24', '32x32', '48x48', '64x64', '128x128', '256x256', '512x512']
foreach size : icon_sizes
  install_data(
    'icons/hicolor' / size / 'apps' / 'io.github.gnostiko.ready2rip.png',
    install_dir: datadir / 'icons/hicolor' / size / 'apps',
  )
endforeach

install_data(
  'icons/hicolor/scalable/apps/io.github.gnostiko.ready2rip.svg',
  install_dir: datadir / 'icons/hicolor/scalable/apps',
)

install_data(
  'icons/hicolor/symbolic/apps/io.github.gnostiko.ready2rip-symbolic.svg',
  install_dir: datadir / 'icons/hicolor/symbolic/apps',
)

# GSettings schema — compile into the build dir so devenv / ninja run work.
install_data(
  'io.github.gnostiko.ready2rip.gschema.xml',
  install_dir: datadir / 'glib-2.0/schemas',
)

gnome.compile_schemas(depend_files: files('io.github.gnostiko.ready2rip.gschema.xml'))

compile_schemas = find_program('glib-compile-schemas', required: false)
if compile_schemas.found()
  test(
    'validate-gschema',
    compile_schemas,
    args: ['--strict', '--dry-run', meson.current_source_dir()],
  )
endif
