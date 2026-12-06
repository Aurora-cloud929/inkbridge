"""Compatibility shim for legacy pip / setuptools (< 61) editable installs."""

from setuptools import find_packages, setup

setup(
    name="inkbridge",
    version="0.2.0",
    description=(
        "12-way editable handwriting notebook converter: "
        "Huawei Notes (.hinote) <-> GoodNotes 6 (.goodnotes) <-> Notein (.in) <-> StarNote (.note)"
    ),
    license="MIT",
    python_requires=">=3.9",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    include_package_data=True,
    package_data={"inkbridge.formats.starnote": ["shell.note"]},
    install_requires=["pypdf>=4.0.0"],
    entry_points={
        "console_scripts": [
            "inkbridge=inkbridge.cli:main",
            "inkbridge-gui=inkbridge.gui:main",
        ],
    },
)
