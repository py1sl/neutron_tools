# -*- coding: utf-8 -*-
"""
Fispact output file reader
S Lilley
March 2019

Amended from the pyne version i wrote some time ago

Module for parsing FISPACT output data
FISPACT and FISPACT-II are bateman equation solvers for transmutation
and fission product yield calculations.  FISPACT-II is developed and maintained
by the UKAEA.
it supports not only neutron irradiation but gamma, proton, deuteron and triton
irradiation. it has support for self shielding and can read endf format nuclear
data
this module has methods for parsing the fispact output file,
extracting data, processing the data

"""
import argparse
import os
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

from neutron_tools.utilities import neut_utilities as ut


ntlogger = ut.get_ntlogger()

Lines = Sequence[str]
FloatOrStr = Union[float, str]
_IMPLICIT_EXPONENT_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))([+-]\d{1,3})$"
)


def _parse_float(value: str) -> float:
    """Convert standard and legacy Fortran exponent strings to floats."""
    value = value.strip().replace("D", "E").replace("d", "e")
    match = _IMPLICIT_EXPONENT_RE.fullmatch(value)
    if match:
        value = f"{match.group(1)}E{match.group(2)}"
    return float(value)


@dataclass
class FispactOutput:
    """ fispact output data"""

    file_name: str = ""
    sumdat: pd.DataFrame = field(default_factory=pd.DataFrame)
    timestep_data: List["FispactTimeStep"] = field(default_factory=list)
    cooling_step_index: Optional[int] = None
    num_cool_step: int = 0   # number of steps after zero keyword
    num_irrad_step: int = 0  # number of steps with flux > 0
    version: str = ""
    isFisII: bool = False
    cpu_time: float = 0.0
    tot_irrad_time: float = 0.0
    tot_fluence: float = 0.0
    ave_flux: float = 0.0
    mass_kg: float = 0.0
    mass_g: float = 0.0
    time_days: List[float] = field(default_factory=list)


@dataclass
class FispactTimeStep:
    """ data for an individual time step can be heating or cooling """

    step_num: int = 1
    step_length: float = 0
    step_time: float = 0
    flux_amp: float = 0
    is_cooling: bool = False
    num_nuclides: int = 0
    alpha_act: float = 0     # bq
    beta_act: float = 0      # bq
    gamma_act: float = 0     # bq
    total_act: float = 0     # bq
    total_act_no_trit: float = 0   # bq
    alpha_heat: float = 0    # kw
    beta_heat: float = 0     # kw
    gamma_heat: float = 0    # kw
    total_heat: float = 0    # kw
    total_heat_no_trit: float = 0   # kw
    num_fissions: float = 0
    neutron_flux: float = 0   # n/cm**2/s
    initial_mass: float = 0   # kg
    total_mass: float = 0     # kg
    density: float = 0        # g/cc
    actinide_burn: float = 0   # %
    appm_h1: FloatOrStr = 0.0
    appm_h2: FloatOrStr = 0.0
    appm_h3: FloatOrStr = 0.0
    appm_he3: FloatOrStr = 0.0
    appm_he4: FloatOrStr = 0.0
    dom_data: pd.DataFrame = field(default_factory=pd.DataFrame)
    inventory: pd.DataFrame = field(default_factory=pd.DataFrame)
    gspec: List[float] = field(default_factory=list)
    composition: pd.DataFrame = field(default_factory=pd.DataFrame)


def read_fis_out(path: str) -> FispactOutput:
    """ parse a fispact output file
        returns fo, a fispact output object
    """
    ntlogger.info("reading FISPACT output file %s", path)
    if not os.path.exists(path):
        raise FileNotFoundError(f"FISPACT output file not found: {path}")

    if not os.path.isfile(path):
        raise ValueError(f"Path is not a file: {path}")

    fo = FispactOutput()
    fo.file_name = path

    try:
        lines = ut.get_lines(path)
    except Exception as e:
        raise IOError(f"Failed to read FISPACT output file {path}: {e}") from e

    fo.version = check_fisp_version(lines)
    fo.isFisII = isFisII(lines)
    fo.sumdat = read_summary_data(lines)
    fo.cooling_step_index = find_first_cooling_index(fo.sumdat)
    fo.ave_flux = read_parameter(lines, "Mean flux")
    fo.tot_irrad_time = read_parameter(lines, "Total irradiation time")
    fo.tot_fluence = read_parameter(lines, "Total fluence")
    fo.num_irrad_step = int(read_parameter(lines, "Number of on-times"))
    fo.mass_kg = read_mass(lines)
    fo.mass_g = fo.mass_kg * 1000

    if fo.isFisII:
        search_string = "fispact run time"
    else:
        search_string = "CPU Time used for case"
    fo.cpu_time = read_parameter(lines, search_string)

    # find where each time step starts
    time_step_inds = []
    for index, line in enumerate(lines):
        if len(line) > 0:
            if line[0:7] == "1 * * *":
                time_step_inds.append(index)

    # Parse time step data
    for i in range(1, len(time_step_inds)):
        start = time_step_inds[i]
        if i + 1 < len(time_step_inds):
            end = time_step_inds[i + 1]
        else:
            end = None
        data = lines[start:end]
        fo.timestep_data.append(read_time_step(data, i))

    ntlogger.info("parsed FISPACT output file %s into %d time steps", path, len(fo.timestep_data))
    return fo


def read_time_step(lines: Lines, i: int) -> FispactTimeStep:
    """ reads a particular time step """
    if not isinstance(lines, (list, tuple)) or len(lines) == 0:
        raise ValueError("lines must be a non-empty list or tuple")

    ts = FispactTimeStep()
    ts.step_num = i + 1

    try:
        ts.step_length = _parse_float(lines[0][50:60])
    except (ValueError, IndexError) as e:
        raise ValueError(f"Failed to parse step_length from line: {lines[0] if lines else 'empty'}") from e

    if "COOLING" in lines[0]:
        ts.is_cooling = True

    ts.step_time = lines[0].split("* * *")[3].strip()

    ind = ut.find_ind(lines, "TOTAL NUMBER OF NUCLIDES PRINTED IN INVENTORY")
    try:
        ts.num_nuclides = int(lines[ind][50:])
    except (ValueError, IndexError) as e:
        raise ValueError(f"Failed to parse num_nuclides at index {ind}") from e

    ind = ut.find_ind(lines, "ALPHA BECQUERELS")
    ts.alpha_act = _parse_float(lines[ind][22:34])
    ts.beta_act = _parse_float(lines[ind][54:66])
    ts.gamma_act = _parse_float(lines[ind][87:99])

    ind = ut.find_ind(lines, "TOTAL ACTIVITY FOR ALL MATERIALS ")
    ts.total_act = _parse_float(lines[ind][40:51])

    ind = ut.find_ind(lines, "TOTAL ACTIVITY EXCLUDING TRITIUM ")
    ts.total_act_no_trit = _parse_float(lines[ind][40:51])

    ind = ut.find_ind(lines, "TOTAL ALPHA HEAT")
    ts.alpha_heat = _parse_float(lines[ind][40:51])
    ts.beta_heat = _parse_float(lines[ind + 1][40:51])
    ts.gamma_heat = _parse_float(lines[ind + 2][40:51])
    ts.total_heat = _parse_float(lines[ind + 2][90:101])
    ts.initial_mass = _parse_float(lines[ind + 3][40:51])
    ts.total_heat_no_trit = _parse_float(lines[ind + 3][90:101])
    ts.total_mass = _parse_float(lines[ind + 4][40:51])
    ts.neutron_flux = _parse_float(lines[ind + 5][40:51])

    ts.num_fissions = _parse_float(lines[ind + 6][39:51])

    ts.actinide_burn = _parse_float(lines[ind + 6][90:101])

    ind = ut.find_ind(lines, "DENSITY")
    ts.density = _parse_float(lines[ind][78:86])

    if ts.total_act > 0.0:
        # added check for E as if <=1E-100 the E is dropped
        ind = ut.find_ind(lines, "APPM OF He  4 ")
        appm_values = [lines[ind + i][23:33] for i in range(5)]
        appm_values = [
            _parse_float(value)
            if any(exponent in value for exponent in "EeDd")
            or _IMPLICIT_EXPONENT_RE.fullmatch(value.strip())
            else value
            for value in appm_values
        ]
        ts.appm_he4, ts.appm_he3, ts.appm_h3, ts.appm_h2, ts.appm_h1 = appm_values
        ind = 1

        ts.dom_data = parse_dominant(lines)
        ts.composition = parse_composition(lines)
        ts.gspec = parse_spectra(lines)
    ts.inventory = parse_inventory(lines)

    return ts


def check_fisp_version(data: Lines) -> str:
    """ Checks which version of fispact was used to produced data
        requires a list with each element being a line from the
        fispact output file
        returns a string of the version name
    """

    sub = "FISPACT VERSION 07.0/0"
    data = data[:50]
    if next((s for s in data if sub in s), None):
        v = "FISP07"
    else:
        v = "FISPACT-II"
    return v


def isFisII(data: Lines) -> bool:
    """boolean check if file is fispact-ii output """
    v = check_fisp_version(data)
    if v == "FISPACT-II":
        return True
    else:
        return False


def find_summary_block(data: Lines, fisII: bool) -> Tuple[int, int]:
    """
    Finds the start and end of the summary block in the data.
    """
    if fisII:
        cool_str = " -----Irradiation Phase-----"
    else:
        cool_str = "  COOLING STEPS"

    try:
        start_ind = data.index(cool_str)
        end_ind = next(i for i, line in enumerate(data) if "0 Mass" in line)
    except ValueError as e:
        raise ValueError("Summary data section could not be found in the file.") from e

    return start_ind, end_ind


def add_time_columns(df: pd.DataFrame, base_time_col: str = "time_years") -> pd.DataFrame:
    """Add time columns in different units based on a base time column

    Args:
        df: pandas DataFrame with time data
        base_time_col: name of the column containing time in years

    Returns:
        DataFrame with additional time columns (days, hours, seconds)
    """
    if not isinstance(df, pd.DataFrame):
        raise ValueError("df must be a pandas DataFrame")
    if base_time_col not in df.columns:
        raise ValueError(f"Column '{base_time_col}' not found in DataFrame")

    # Constants for time conversions - precomputed for better performance
    DAYS_PER_YEAR = 365.4
    HOURS_PER_YEAR = 365.4 * 24
    SECONDS_PER_YEAR = 365.4 * 24 * 3600

    # Vectorized multiplication with precomputed factors
    df["time_days"] = df[base_time_col] * DAYS_PER_YEAR
    df["time_hours"] = df[base_time_col] * HOURS_PER_YEAR
    df["time_secs"] = df[base_time_col] * SECONDS_PER_YEAR

    return df


def read_summary_data(data: Lines) -> pd.DataFrame:
    """ Processes the summary block at the end of the file"""

    fisII = isFisII(data)
    start_ind, end_ind = find_summary_block(data, fisII)
    end_ind = [i for i, line in enumerate(data) if "0 Mass" in line]
    sum_lines = data[start_ind + 1:end_ind[0]]
    sum_data = []
    time_yrs = []
    act = []
    act_un = []
    dr = []
    dr_un = []
    heat = []
    heat_un = []
    ing = []
    ing_un = []
    inhal = []
    inhal_un = []
    trit = []
    cooling = []
    to = 0
    is_cooling = False

    for line in sum_lines:
        if fisII:
            if line[1] == "-":
                to = time_yrs[-1]
                is_cooling = True

            else:
                time_yrs.append(_parse_float(line[24:32]) + to)
                act.append(_parse_float(line[35:43]))
                dr.append(_parse_float(line[58:66]))
                heat.append(_parse_float(line[81:89]))
                ing.append(_parse_float(line[104:112]))
                inhal.append(_parse_float(line[127:135]))
                trit.append(_parse_float(line[150:158]))
                cooling.append(is_cooling)

        else:
            time_yrs.append(_parse_float(line[20:28]))
            act.append(_parse_float(line[31:39]))
            dr.append(_parse_float(line[54:62]))
            heat.append(_parse_float(line[77:85]))
            ing.append(_parse_float(line[100:108]))
            inhal.append(_parse_float(line[123:131]))
            trit.append(_parse_float(line[146:154]))

    sum_data.append(time_yrs)
    sum_data.append(act)
    sum_data.append(dr)
    sum_data.append(heat)
    sum_data.append(ing)
    sum_data.append(inhal)
    sum_data.append(trit)
    sum_data.append(act_un)
    sum_data.append(dr_un)
    sum_data.append(heat_un)
    sum_data.append(ing_un)
    sum_data.append(inhal_un)
    sum_data.append(cooling)

    # convert to dataframe
    col_heads = ["time_years", "act", "dose_rate", "heating", "ingestion",
                 "inhalation", "tritium", "act_un", "dr_un", "heat_un",
                 "ing_un", "inhal_un", "is_cooling"]
    sum_data = pd.DataFrame(sum_data)
    sum_data = sum_data.transpose()
    sum_data.columns = col_heads

    # add columns for time in days, hrs, seconds using helper function
    sum_data = add_time_columns(sum_data, "time_years")

    return sum_data


def retrieve_cooling_data(sum_data: pd.DataFrame) -> pd.DataFrame:
    """ filters the data summary to only include data from the cooling
    phase """
    # filters to is_cooling true values
    cooling_data = sum_data[sum_data["is_cooling"]]
    return cooling_data


def parse_dominant(data: Lines) -> pd.DataFrame:
    """parse dominant nuclides section and return a list of lists """
    if not isinstance(data, (list, tuple)) or len(data) == 0:
        raise ValueError("data must be a non-empty list or tuple")

    p1_ind = ut.find_ind(data, "DOMINANT NUCLIDES")
    data = data[p1_ind:]
    d1_ind = ut.find_ind(data, "(Bq) ")
    d2_ind = ut.find_ind(data, "GAMMA HEAT")
    topset = data[d1_ind + 2:d2_ind - 1]
    topset = np.array(topset)
    lowerset = data[d2_ind + 3:]

    # Pre-allocate numpy arrays for better performance
    n_top = len(topset)
    act_nuc = [None] * n_top
    act = np.zeros(n_top)
    act_percent = np.zeros(n_top)
    heat_nuc = [None] * n_top
    heat = np.zeros(n_top)
    heat_percent = np.zeros(n_top)
    dr_nuc = [None] * n_top
    dr = np.zeros(n_top)
    dr_percent = np.zeros(n_top)

    # Use enumerate for indexing instead of append
    for i, tl in enumerate(topset):
        try:
            act_nuc[i] = tl[7:13].replace(" ", "")
            act[i] = _parse_float(tl[15:25])
            act_percent[i] = _parse_float(tl[27:36])
            heat_nuc[i] = tl[38:44].replace(" ", "")
            heat[i] = _parse_float(tl[46:56])
            heat_percent[i] = _parse_float(tl[58:67])
            dr_nuc[i] = tl[69:75].replace(" ", "")
            dr[i] = _parse_float(tl[77:87])
            dr_percent[i] = _parse_float(tl[89:98])
        except (ValueError, IndexError) as e:
            raise ValueError(f"Error parsing dominant nuclide line: '{tl}': {e}") from e

    # Parse lower set with pre-allocation
    gheat_nuc = []
    gheat = []
    gheat_percent = []
    bheat_nuc = []
    bheat = []
    bheat_percent = []

    for ll in lowerset:
        if ll[0] == "1":
            break
        try:
            gheat_nuc.append(ll[7:13].replace(" ", ""))
            gheat.append(_parse_float(ll[15:25]))
            gheat_percent.append(_parse_float(ll[27:36]))
            bheat_nuc.append(ll[38:44].replace(" ", ""))
            bheat.append(_parse_float(ll[46:56]))
            bheat_percent.append(_parse_float(ll[58:67]))
        except (ValueError, IndexError) as e:
            raise ValueError(f"Error parsing dominant nuclide lower line: '{ll}': {e}") from e

    dom_data = pd.DataFrame()
    dom_data["act_nuc"] = act_nuc
    dom_data["act"] = act
    dom_data["act_percent"] = act_percent
    dom_data["heat_nuc"] = heat_nuc
    dom_data["heat"] = heat
    dom_data["heat_percent"] = heat_percent
    dom_data["dr_nuc"] = dr_nuc
    dom_data["dr"] = dr
    dom_data["dr_percent"] = dr_percent
    dom_data["gheat_nuc"] = gheat_nuc
    dom_data["gheat"] = gheat
    dom_data["gheat_percent"] = gheat_percent
    dom_data["bheat_nuc"] = bheat_nuc
    dom_data["bheat"] = bheat
    dom_data["bheat_percent"] = bheat_percent

    return dom_data


def parse_composition(data: Lines) -> pd.DataFrame:
    """ parse compostions section
        returns dataframe with two columns, one with name of element,
        one with the number of atoms
    """
    if not isinstance(data, (list, tuple)) or len(data) == 0:
        raise ValueError("data must be a non-empty list or tuple")

    start = ut.find_ind(data, "COMPOSITION  OF  MATERIAL  BY  ELEMENT") + 5
    end = ut.find_ind(data, "GAMMA SPECTRUM AND ENERGIES/SECOND") - 3

    data = data[start:end]
    ele_list = []
    atoms = []

    for line in data:
        try:
            ele_list.append(line[12:14])
            atoms.append(_parse_float(line[20:30]))
        except (ValueError, IndexError) as e:
            raise ValueError(f"Error parsing composition line: '{line}': {e}") from e

    composition = pd.DataFrame()
    composition["element"] = ele_list
    composition["atoms"] = atoms

    # Calculate the total number of atoms
    total_atoms = composition["atoms"].sum()

    # Compute the atom fraction for each element using vectorized operation
    composition["atom_fraction"] = composition["atoms"] / total_atoms

    return composition


def parse_spectra(data: Lines) -> List[float]:
    """ reads gamma spectra data for each timestep
        returns list of length 24 corresponding to 24 gamma energy groups
        data is in gamma/s/cc
    """
    if not isinstance(data, (list, tuple)) or len(data) == 0:
        raise ValueError("data must be a non-empty list or tuple")

    p1 = ut.find_ind(data, "GAMMA SPECTRUM AND ENERGIES/SECOND")

    # check data is long enough - checks for bad files
    if len(data) < p1 + 31:
        raise ValueError(f"data is too short for complete gamma spectra: length {len(data)}, need at least {p1 + 31}")

    data = data[p1 + 7:p1 + 31]
    spectra = []
    for line in data:
        try:
            spectra.append(_parse_float(line[130:141]))
        except (ValueError, IndexError) as e:
            raise ValueError(f"Error parsing gamma spec line: '{line}': {e}") from e
    return spectra


def parse_inventory(data: Lines) -> pd.DataFrame:
    """ parse inventory data
        returns a list of lists with all data from the inventory
        section of the times step in order:
        nuclide name,
        # of atoms,
        mass in grams,
        activity in bq,
        beta energy in kw
        alpha energy in kw
        gamma energy in kw
        dose rate in Sv/hr
    """
    if not isinstance(data, (list, tuple)) or len(data) == 0:
        raise ValueError("data must be a non-empty list or tuple")

    inv = []
    p2 = ut.find_ind(data, "0  TOTAL NUMBER OF NUCLIDES PRINTED IN INVENTORY")
    data = data[4:p2]
    for nuc in data:
        try:
            nuc_data = [nuc[2:8], _parse_float(nuc[14:25]),
                        _parse_float(nuc[28:37]), _parse_float(nuc[40:49]),
                        _parse_float(nuc[52:61]), _parse_float(nuc[64:72]),
                        _parse_float(nuc[75:84]), _parse_float(nuc[87:96])]
            inv.append(nuc_data)
        except (ValueError, IndexError) as e:
            raise ValueError(f"Error parsing inventory line: '{nuc}': {e}") from e

    col_heads = ["nuclide", "atoms", "mass", "act", "b_energy", "a_energy",
                 "g_energy", "dose_rate"]
    inv = pd.DataFrame(inv, columns=col_heads)
    inv["element"] = inv["nuclide"].astype(str).str[0:2]
    inv["element"] = inv["element"].str.strip()
    inv["A"] = inv["nuclide"].astype(str).str[2:]
    inv["A"] = inv["A"].str.strip()
    inv["nuclide"] = inv["nuclide"].str.replace(" ", "")

    return inv


def read_mass(lines: Lines) -> float:
    """ find and read in the mass line """
    mass_pattern = re.compile(r"^0\s+Mass of material input\s*=\s*([0-9.Ee+-]+)\s*kg\.")
    for line in lines:
        line = line.strip()
        match = mass_pattern.match(line)
        if match:
            return _parse_float(match.group(1))
    return 0.0


def find_first_cooling_index(sumdat: pd.DataFrame) -> Optional[int]:
    """ finds the first index  """
    result = sumdat[sumdat["is_cooling"]]
    if not result.empty:
        index = result.index[0]
    else:
        index = None

    return index


def read_parameter(data: Lines, sub: str) -> float:
    """ finds and cleans integral values in each timestep"""
    if not isinstance(data, (list, tuple)) or len(data) == 0:
        raise ValueError("data must be a non-empty list or tuple")

    ind = ut.find_ind(data, sub)
    line = data[ind]
    line = line.split("=")
    if len(line) < 2:
        raise ValueError(f"Could not parse parameter line for '{sub}': {data[ind]}")
    line = line[1].strip()
    line = line.split(" ")
    try:
        param = _parse_float(line[0])
    except (ValueError, IndexError) as e:
        raise ValueError(f"Could not convert parameter value to float for '{sub}': {line}") from e
    return param


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="reads fispact output file")
    parser.add_argument("input", help="path to the fispact output file")
    args = parser.parse_args()

    read_fis_out(args.input)
