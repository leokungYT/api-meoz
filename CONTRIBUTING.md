# Contributing

Read [setup](docs/SETUP.md) and [architecture](docs/ARCHITECTURE.md) first. Prefer
`src/` for new work; `code/BOTGEAR.py` and `code/ScanRuby_TRICKET.py` are standalone
legacy applications. Use English for identifiers, comments, commit messages and
technical documentation. Preserve the existing Thai/English UI support.

## Workflow

1. Fork and clone the repository, then create a focused branch:

   ```powershell
   git switch -c feature/describe-the-change
   ```

2. Install `requirements-dev.txt` into a local virtual environment.
3. Describe the concrete problem and intended behavior. For image-recognition
   changes, record the emulator resolution, mode and relevant game screen.
4. Keep the patch focused. Discuss new dependencies, large refactors and account
   storage changes before including them in a feature patch.
5. Add meaningful offline regression coverage where possible. Keep real-device
   validation separate and use a dedicated emulator with disposable test data.
6. Run checks, review staged files and submit a pull request.

## Checks before a pull request

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s code -p test_runtime_regressions.py -v
.\.venv\Scripts\python.exe -m pyflakes src\path_to_changed_file.py
git diff --check
git status --short
```

Replace the example Python path with each modified file. Compilation alone does
not catch undefined names. Existing modules, especially `src/config.py` and the
legacy applications, have some unused-import warnings; distinguish them from new
warnings and do not hide undefined-name errors.

For UI changes, open the app, switch languages/themes and exercise the controls.
For worker changes, verify start, stop, normal completion and failure recovery.
State whether tests used mocks or an actual emulator.

## Pull request description

Lead with the problem and resulting behavior. Include the affected mode/module,
reproduction steps, validation results, dependency/configuration changes and
remaining limitations. Explain any migration that users must perform.

Keep account XML, webhook URLs, machine-specific settings, certificates and logs
out of the patch. Check new files as well as modified files. `.gitignore` does not
remove files that Git already tracks. Use synthetic fixtures instead of account
exports when contributing a test.

## Design constraints

- Preserve the startup/import ordering and cross-process ownership documented in
  the architecture guide.
- Keep `automation/bot.py` together unless a separate architectural change is
  agreed; modes share substantial helper state.
- Query the internal device service instead of resetting the global ADB server
  from a new utility.
- Preserve account backups on failure and never silently overwrite an output.
- Keep ttkbootstrap initialization in the capture-tool child process.
- Do not restore application login or dependencies on former vendor services.

## Licensing

The project's original source code and documentation use the [MIT License](LICENSE).
Submit contributions that you have the right to provide under these terms, and
preserve existing copyright and license notices. You can maintain and distribute
your own fork without submitting a pull request here.

Third-party dependencies, bundled binaries and game assets retain their own
rights and licenses. Do not represent the project license as covering materials
owned by someone else or remove third-party notices.
