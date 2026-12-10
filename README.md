![SeaSTAR Logo](seastar-logo-text.png)

SeaSTAR (Sea-faring System for Tagging, Attribution and Redistribution) is a CLI and GUI application for processing biodiversity data collected at sea.

> [!NOTE]
> If you're looking for how we use SeaSTAR at NOC, or for the Streamlit application using SeaSTAR, head to [amandaelineau-stack/IFCB2EcoTaxa](https://github.com/amandaelineau-stack/IFCB2EcoTaxa)

## Use cases
Currently SeaSTAR focuses on processing data collected on the IFCB instrument. It has functionality for interactions with EcoTaxa and CRAB. This repository also includes a Streamlit app used by the phytoplankton team at NOC to process IFCB data, which uses SeaSTAR internally.

## How to install
SeaSTAR is avaliable on PIP:

```
$ pip install seastartool
Collecting seastartool
  Downloading seastartool-0.1-py3-none-any.whl.metadata (1.1 kB)
[...]
Successfully installed seastartool-0.1
```

SeaSTAR has in-built help which you can access using:
```
$ seastar --help
```

## How to use

For further guides on **how to use the CLI software** (such as to extract features or generate EcoTaxa tables), see the [wiki](https://github.com/NOC-OI/seastar/wiki).
