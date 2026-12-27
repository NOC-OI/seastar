import os
import libifcb
from datetime import datetime, timezone
import csv
import json
import re
import zipfile
import io
import time

csv.field_size_limit(1024 * 1024 * 1024)

def is_number_column(values):
    """True when every non-empty value reads as a number that keeps its meaning as a float.
    Codes with a leading zero (times like 085726, station 007) stay text."""
    values = [v.strip() for v in values if v is not None and v.strip() != ""]
    for v in values:
        try:
            float(v)
        except ValueError:
            return False
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return False
    return len(values) > 0

# Values of the trigger that produced each image, from the .adc file: libifcb key -> column name, written as
# object_<name>. Every number column ends with its unit (McLane IFCB manual Rev. 20.E.05, appendix C);
# start_point and signal_length are left out: placeholders of older hardware, always 0.
TRIGGER_COLUMNS = {"run_time": "run_time_s", "grab_time_start": "grab_time_start_s", "trigger_number": "trigger_number",
                   "peak_a": "peak_a_v", "pmt_a": "pmt_a_v", "peak_b": "peak_b_v", "pmt_b": "pmt_b_v",
                   "grab_time_end": "grab_time_end_s", "adc_time": "adc_time_s", "inhibit_time": "inhibit_time_s",
                   "status": "status", "time_of_flight": "time_of_flight_us"}

# Instrument settings and counts of the bin, from the .hdr file: libifcb key -> column name, written as acq_<name>.
# An IFCB keeps two sets of settings: sample_type says which one the run used (Normal, or Alternative for alt_).
# The manual gives no unit for the flashlamp control value and the camera gain.
HDR_SETTINGS = {"sample_type": "sample_type", "camera_gain": "camera_gain",
                "syringe_sample_volume": "syringe_sample_volume_ml",
                "flashlamp_control_voltage": "flashlamp_control_voltage",
                "pmt_trigger_selection_daq_mcc_only": "pmt_trigger_selection_daq_mcc_only",
                "pmt_a_high_voltage": "pmt_a_high_voltage_v",
                "pmt_a_trigger_threshold_daq_mcc_only": "pmt_a_trigger_threshold_daq_mcc_only_v",
                "pmt_b_high_voltage": "pmt_b_high_voltage_v",
                "pmt_b_trigger_threshold_daq_mcc_only": "pmt_b_trigger_threshold_daq_mcc_only_v",
                "alt_syringe_sample_volume": "alt_syringe_sample_volume_ml",
                "alt_flashlamp_control_voltage": "alt_flashlamp_control_voltage",
                "alt_pmt_trigger_selection_daq_mcc_only": "alt_pmt_trigger_selection_daq_mcc_only",
                "alt_pmt_a_high_voltage": "alt_pmt_a_high_voltage_v",
                "alt_pmt_a_trigger_threshold_daq_mcc_only": "alt_pmt_a_trigger_threshold_daq_mcc_only_v",
                "alt_pmt_b_high_voltage": "alt_pmt_b_high_voltage_v",
                "alt_pmt_b_trigger_threshold_daq_mcc_only": "alt_pmt_b_trigger_threshold_daq_mcc_only_v",
                "trigger_count": "trigger_count", "roi_count": "roi_count"}
HDR_TEXT_SETTINGS = ["sample_type"]


def hdr_value(header, key):
    """A setting of the .hdr: text, a number, or None if this IFCB does not record it"""
    value = header.get(key)
    if value is None or value.strip() == "":
        return None
    if key in HDR_TEXT_SETTINGS:
        return value.strip()
    try:
        return float(value)
    except ValueError:
        return None


class IFCBEntryProvider:
    def __init__(self, roi_readers, ifcb_ids, job_object, with_images = True, options = {}):
        self.roi_readers = roi_readers
        self.ifcb_ids = ifcb_ids
        self.with_images = with_images
        self.job_object = job_object
        self.reader_index = 0
        self.index = 0
        self.options = options
        self.column_sources = {}
        self.match_data_keys = {}
        self.process_time = datetime.now(timezone.utc) # Explicitly ask for UTC to ensure consistency

        self.mangle_nulls = False
        self.allow_short_names = False

        if "mangle_nulls" in self.options.keys():
            self.mangle_nulls = self.options["mangle_nulls"]

        if "allow_short_names" in self.options.keys():
            self.allow_short_names = self.options["allow_short_names"]

        self.ecotaxa_table_header = {
                "object_id": "[t]",
                "object_date": "[t]",
                "object_time": "[t]",
                "object_roi_width": "[f]",
                "object_roi_height": "[f]",
                "process_id": "[t]",
                "process_date": "[t]",
                "process_time": "[t]",
                "process_pixel_um": "[f]",
                "process_feature_extractor": "[t]",
                "acq_id": "[t]",
                "acq_operator": "[t]",
                "acq_instrument": "[t]",
                "acq_sn": "[t]",
                "sample_id": "[t]",
            }
        # The trigger values are values of each image: object columns (one acquisition = one bin)
        for name in TRIGGER_COLUMNS.values():
            self.ecotaxa_table_header["object_" + name] = "[f]"
        # The instrument settings of the bin, from its .hdr file
        for key, name in HDR_SETTINGS.items():
            self.ecotaxa_table_header["acq_" + name] = "[t]" if key in HDR_TEXT_SETTINGS else "[f]"

        self.static_additions = {
            }

        self.key_translations = {
                "lat": ("[f]", "object_lat"),
                "latitude": ("[f]", "object_lat"),
                "lon": ("[f]", "object_lon"),
                "long": ("[f]", "object_lon"),
                "longitude": ("[f]", "object_lon"),
                "depth_min": ("[f]", "object_depth_min"),
                "depth_max": ("[f]", "object_depth_max"),
                "feature_extractor": ("[t]", "process_feature_extractor"),
                "volume_imaged": ("[f]", "acq_volimage"),
                "max_esd_save_threshold": ("[f]", "acq_max_esd"),
                "min_esd_save_threshold": ("[f]", "acq_min_esd"),
                "area": ("[f]", "object_area"),
                "convexarea": ("[f]", "object_convexarea"),
                "convexperimeter": ("[f]", "object_convexperimeter"),
                "extent": ("[f]", "object_extent"),
                "equivdiameter": ("[f]", "object_equivdiameter"),
                "eccentricity": ("[f]", "object_eccentricity"),
                "boundingbox_ywidth": ("[f]", "object_boundingbox_ywidth"),
                "boundingbox_xwidth": ("[f]", "object_boundingbox_xwidth"),
                "biovolume": ("[f]", "object_biovolume"),
                "bflip": ("[f]", "object_bflip"),
                "b90": ("[f]", "object_b90"),
                "b180": ("[f]", "object_b180"),
                "area_over_perimetersquared": ("[f]", "object_area_over_perimetersquared"),
                "area_over_perimeter": ("[f]", "object_area_over_perimeter"),
                "texture_uniformity": ("[f]", "object_texture_uniformity"),
                "texture_third_moment": ("[f]", "object_texture_third_moment"),
                "texture_smoothness": ("[f]", "object_texture_smoothness"),
                "texture_entropy": ("[f]", "object_texture_entropy"),
                "texture_average_gray_level": ("[f]", "object_texture_average_gray_level"),
                "texture_average_contrast": ("[f]", "object_texture_average_contrast"),
                "surfacearea": ("[f]", "object_surfacearea"),
                "summedsurfacearea": ("[f]", "object_summedsurfacearea"),
                "summedperimeter": ("[f]", "object_summedperimeter"),
                "summedminoraxislength": ("[f]", "object_summedminoraxislength"),
                "summedmajoraxislength": ("[f]", "object_summedmajoraxislength"),
                "summedconvexperimeter_over_perimeter": ("[f]", "object_summedconvexperimeter_over_perimeter"),
                "summedconvexperimeter": ("[f]", "object_summedconvexperimeter"),
                "summedconvexarea": ("[f]", "object_summedconvexarea"),
                "summedbiovolume": ("[f]", "object_summedbiovolume"),
                "summedarea": ("[f]", "object_summedarea"),
                "solidity": ("[f]", "object_solidity"),
                "shapehist_skewness_normeqd": ("[f]", "object_shapehist_skewness_normeqd"),
                "shapehist_median_normeqd": ("[f]", "object_shapehist_median_normeqd"),
                "shapehist_mean_normeqd": ("[f]", "object_shapehist_mean_normeqd"),
                "shapehist_kurtosis_normeqd": ("[f]", "object_shapehist_kurtosis_normeqd"),
                "rwhalfpowerintegral": ("[f]", "object_rwhalfpowerintegral"),
                "rwcenter2total_powerratio": ("[f]", "object_rwcenter2total_powerratio"),
                "rotatedboundingbox_ywidth": ("[f]", "object_rotatedboundingbox_ywidth"),
                "rotatedboundingbox_xwidth": ("[f]", "object_rotatedboundingbox_xwidth"),
                "rotated_boundingbox_solidity": ("[f]", "object_rotated_boundingbox_solidity"),
                "roi_number": ("[f]", "object_roi_number"),
                "representativewidth": ("[f]", "object_representativewidth"),
                "perimeter": ("[f]", "object_perimeter"),
                "orientation": ("[f]", "object_orientation"),
                "numblobs": ("[f]", "object_numblobs"),
                "minoraxislength": ("[f]", "object_minoraxislength"),
                "minferetdiameter": ("[f]", "object_minferetdiameter"),
                "maxferetdiameter": ("[f]", "object_maxferetdiameter"),
                "majoraxislength": ("[f]", "object_majoraxislength"),
                "hflip_over_h180": ("[f]", "object_hflip_over_h180"),
                "hflip": ("[f]", "object_hflip"),
                "h90_over_hflip": ("[f]", "object_h90_over_hflip"),
                "h90_over_h180": ("[f]", "object_h90_over_h180"),
                "h90": ("[f]", "object_h90"),
                "h180": ("[f]", "object_h180"),
            }

        if "bind_column" in self.options.keys():
            for bindcol_strdef in self.options["bind_column"]:
                bindcol_def = bindcol_strdef.split(":")
                if len(bindcol_def) != 3:
                    raise RuntimeError("Could not parse bind column definition: \"" + bindcol_strdef+ "\". Make sure bind column definitions are in the format <input_column>:<f|t>:<output_column> (e.g. --bindcol \"Salinity PSU:f:sample_salinity_psu\").")
                self.key_translations[bindcol_def[0]] = ("[" + bindcol_def[1] + "]", bindcol_def[2])


        if "ship_name" in self.options.keys():
            self.static_additions["sample_ship"] = self.options["ship_name"]
            self.ecotaxa_table_header["sample_ship"] = "[t]"
        if "cruise_name" in self.options.keys():
            self.static_additions["sample_cruise"] = self.options["cruise_name"]
            self.ecotaxa_table_header["sample_cruise"] = "[t]"
        if "project_name" in self.options.keys():
            self.static_additions["sample_project"] = self.options["project_name"]
            self.ecotaxa_table_header["sample_project"] = "[t]"
        if "station_id" in self.options.keys():
            self.static_additions["sample_stationid"] = self.options["station_id"]
            self.ecotaxa_table_header["sample_stationid"] = "[t]"
        if "ctd_cast" in self.options.keys():
            self.static_additions["sample_ctdcast"] = self.options["ctd_cast"]
            self.ecotaxa_table_header["sample_ctdcast"] = "[t]"
        if "sample_barcode" in self.options.keys():
            self.static_additions["sample_barcode"] = self.options["sample_barcode"]
            self.ecotaxa_table_header["sample_barcode"] = "[t]"
        if "sample_comment" in self.options.keys():
            self.static_additions["sample_comment"] = self.options["sample_comment"]
            self.ecotaxa_table_header["sample_comment"] = "[t]"
        if "sampling_gear" in self.options.keys():
            self.static_additions["sample_samplinggear"] = self.options["sampling_gear"]
            self.ecotaxa_table_header["sample_samplinggear"] = "[t]"
        if "initial_collected_volume_m3" in self.options.keys():
            self.static_additions["sample_initial_col_vol_m3"] = self.options["initial_collected_volume_m3"]
            self.ecotaxa_table_header["sample_initial_col_vol_m3"] = "[f]"
        if "concentrated_sample_volume_m3" in self.options.keys():
            self.static_additions["sample_concentrated_sample_volume"] = self.options["concentrated_sample_volume_m3"]
            self.ecotaxa_table_header["sample_concentrated_sample_volume"] = "[f]"
        if "dilution_factor" in self.options.keys():
            self.static_additions["sample_dilution_factor"] = self.options["dilution_factor"]
            self.ecotaxa_table_header["sample_dilution_factor"] = "[f]"
        if "operator_name" in self.options.keys():
            if not self.allow_short_names:
                if len(self.options["operator_name"]) < 5:
                    raise RuntimeError("Are you sure \"" + self.options["operator_name"] + "\" is a full name? To force allowing names shorter than 5 characters, use the option \"--reallyignoreshortnames\"")
            self.static_additions["sample_operator"] = self.options["operator_name"]
            self.ecotaxa_table_header["sample_operator"] = "[t]"
        if "dilution_method" in self.options.keys():
            self.static_additions["sample_dilution_method"] = self.options["dilution_method"]
            self.ecotaxa_table_header["sample_dilution_method"] = "[t]"
        if "fixative" in self.options.keys():
            self.static_additions["sample_fixative"] = self.options["fixative"]
            self.ecotaxa_table_header["sample_fixative"] = "[t]"
        if "sieve_min_um" in self.options.keys():
            self.static_additions["sample_sieve_min_um"] = self.options["sieve_min_um"]
            self.ecotaxa_table_header["sample_sieve_min_um"] = "[f]"
        if "sieve_max_um" in self.options.keys():
            self.static_additions["sample_sieve_max_um"] = self.options["sieve_max_um"]
            self.ecotaxa_table_header["sample_sieve_max_um"] = "[f]"
        if "feature_extractor_min_thresh" in self.options.keys():
            self.static_additions["process_min_thresh"] = self.options["feature_extractor_min_thresh"]
            self.ecotaxa_table_header["process_min_thresh"] = "[f]"
        if "feature_extractor_max_thresh" in self.options.keys():
            self.static_additions["process_max_thresh"] = self.options["feature_extractor_max_thresh"]
            self.ecotaxa_table_header["process_max_thresh"] = "[f]"
        if "um_per_pixel" in self.options.keys():
            self.static_additions["process_pixel_um"] = self.options["um_per_pixel"]
            self.ecotaxa_table_header["process_pixel_um"] = "[f]"
        if "sample_depth" in self.options.keys():
            self.static_additions["sample_depth_min"] = self.options["sample_depth"]
            self.ecotaxa_table_header["sample_depth_min"] = "[f]"
            self.static_additions["sample_depth_max"] = self.options["sample_depth"]
            self.ecotaxa_table_header["sample_depth_max"] = "[f]"
        if "meta_qc_by" in self.options.keys():
            if not self.allow_short_names:
                if len(self.options["meta_qc_by"]) < 5:
                    raise RuntimeError("Are you sure \"" + self.options["meta_qc_by"] + "\" is a full name? To force allowing names shorter than 5 characters, use the option \"--reallyignoreshortnames\"")
            self.static_additions["sample_meta_qc_by"] = self.options["meta_qc_by"]
            self.ecotaxa_table_header["sample_meta_qc_by"] = "[t]"



        if self.with_images:
            self.job_object.log_function("Creating EcoTaxa table for use alongside an image upload")
            self.ecotaxa_table_header["img_file_name"] = "[t]"
            self.ecotaxa_table_header["img_rank"] = "[f]"
        else:
            self.job_object.log_function("Creating EcoTaxa table only, without images")

        self.total_rois = 0
        for roi_reader in roi_readers:
            self.total_rois += len(roi_reader.rows)


    def add_csv_file(self, csv_fd, csv_filename):
        metadata_dict = list(csv.DictReader(csv_fd))
        if len(metadata_dict) > 0:
            dict_keys = metadata_dict[0].keys()
            dict_keys_sclu = {}
            bound_keys = []
            unbound_keys = []

            for dict_key in dict_keys:
                dict_keys_sclu[dict_key.lower()] = dict_key

            can_join_dict = False
            metadata_dict_info = {
                    "data_keys": [],
                    "filename": csv_filename
                }
            bin_id_regex = re.compile(r'D[0-9]{8}T[0-9]{6}_IFCB[0-9]+')

            bin_names = ["bin", "filename", "Bin", "BIN", "Filename", "FileName"]
            bin_matches = list(map(lambda v: v in dict_keys, bin_names))

            if any(bin_matches):
                can_join_dict = True
                bin_match_index = next((x[0] for x in enumerate(bin_matches) if x[1]), None) # SHOULD never be None, as any() should filter out this case. Returns first index of match
                bound_keys.append(bin_names[bin_match_index])
                metadata_dict_info["bin_key_column"] = bin_names[bin_match_index]

            roi_names = ["roi_number", "roi_index", "ROI#"]
            roi_matches = list(map(lambda v: v in dict_keys, roi_names))

            if any(roi_matches):
                can_join_dict = True
                roi_match_index = next((x[0] for x in enumerate(roi_matches) if x[1]), None)
                bound_keys.append(roi_names[roi_match_index])
                metadata_dict_info["roi_key_column"] = roi_names[roi_match_index]
                result = bin_id_regex.search(csv_filename)
                metadata_dict_info["bin_match"] = result.group()
                metadata_dict_info["roi_key_index"] = {}
                for row_index in range(len(metadata_dict)):
                    metadata_dict_info["roi_key_index"][int(metadata_dict[row_index][metadata_dict_info["roi_key_column"]])] = row_index

            if can_join_dict:
                metadata_dict_info["dict"] = metadata_dict
                matched_ecotaxa_columns = []
                matched_ecotaxa_types = []
                match_data_keys = []

                for candidate_key in self.key_translations.keys():
                    if candidate_key in dict_keys:
                        match_data_keys.append(candidate_key)
                        bound_keys.append(candidate_key)
                        matched_ecotaxa_types.append(self.key_translations[candidate_key][0])
                        matched_ecotaxa_columns.append(self.key_translations[candidate_key][1])
                    elif candidate_key in dict_keys_sclu.keys(): # Match via snake_cased version if no initial match
                        match_data_keys.append(dict_keys_sclu[candidate_key])
                        bound_keys.append(dict_keys_sclu[candidate_key])
                        matched_ecotaxa_types.append(self.key_translations[candidate_key][0])
                        matched_ecotaxa_columns.append(self.key_translations[candidate_key][1])

                # Per-ROI tables are feature files: every other column is a feature, bound as object_<name>
                is_feature_table = "roi_key_column" in metadata_dict_info
                for candidate_key in dict_keys:
                    if candidate_key not in bound_keys:
                        if is_feature_table and candidate_key == "roi_id":
                            continue # Same value as object_id
                        if is_feature_table:
                            match_data_keys.append(candidate_key)
                            bound_keys.append(candidate_key)
                            matched_ecotaxa_types.append("[f]")
                            matched_ecotaxa_columns.append("object_" + candidate_key.lower())
                        else:
                            unbound_keys.append(candidate_key)

                if len(unbound_keys) > 0:
                    built_bindcol = ""
                    for unbound_key in unbound_keys:
                        column_type = "f" if is_number_column([row[unbound_key] for row in metadata_dict]) else "t"
                        built_bindcol += "\"" + unbound_key + ":" + column_type + ":sample_" + unbound_key.lower().replace(" ", "_") + "\" "
                    self.job_object.log_function("WARNING: No mapping for keys: " + str(unbound_keys))
                    self.job_object.log_function("These columns will be IGNORED and will not be transferred to EcoTaxa")
                    self.job_object.log_function("If you want these columns bound into the EcoTaxa table, use the --bindcol function, e.g.:")
                    self.job_object.log_function("--bindcol " + built_bindcol[:-1])

                for column_index in range(len(matched_ecotaxa_columns)):
                    if matched_ecotaxa_columns[column_index] not in self.column_sources.keys():
                        self.column_sources[matched_ecotaxa_columns[column_index]] = []
                    self.ecotaxa_table_header[matched_ecotaxa_columns[column_index]] = matched_ecotaxa_types[column_index]
                    self.match_data_keys[matched_ecotaxa_columns[column_index]] = match_data_keys[column_index]
                    self.column_sources[matched_ecotaxa_columns[column_index]].append(metadata_dict_info)

                self.job_object.log_function("Loading metadata file \"" + csv_filename + "\" with " + str(len(metadata_dict_info["dict"])) + " rows")
            else:
                raise RuntimeError("CSV file \"" + csv_filename + "\" could not be joined! No filename, bin or roi_number column could be found")
        else:
            self.job_object.log_function("Skipping metadata file \"" + csv_filename + "\" with zero rows")

    def __iter__(self):
        return self

    def __next__(self):
        if self.index < len(self.roi_readers[self.reader_index].rois):
            roi = self.roi_readers[self.reader_index].rois[self.index]
            dt = datetime.strptime(self.ifcb_ids[self.reader_index].split("_")[0], "D%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) # We expect all timestamps incoming to be in UTC
            observation_id = self.ifcb_ids[self.reader_index] + "_" + str(roi.index).zfill(5)
            ifcb_bin = self.ifcb_ids[self.reader_index]
            trigger_values = {}
            for key in roi.trigger.raw.keys():
                trigger_values[key] = float(roi.trigger.raw[key])
            ifcb_sn = self.ifcb_ids[self.reader_index].split("_")[1][4:]
            extents = [(0, roi.array.shape[0]), (0, roi.array.shape[1])]
            origin_extents = roi.array.shape

            record = {
                "object_id": observation_id,
                "object_date": dt.strftime("%Y-%m-%d"),
                "object_time":  dt.strftime("%H:%M:%S"),
                "object_roi_width": int(trigger_values["roi_width"]),
                "object_roi_height": int(trigger_values["roi_height"]),
                "process_id": ifcb_bin + "_SeaSTAR",
                "process_date": self.process_time.strftime("%Y-%m-%d"),
                "process_time": self.process_time.strftime("%H:%M:%S"),
                "acq_id": ifcb_bin, # One acquisition per bin: the IFCB samples and analyses by itself
                "acq_instrument": "IFCB",
                "acq_sn": "IFCB" + ifcb_sn, # As IFCB users name their instrument
                "acq_operator": self.options["operator_name"],
                "sample_id": ifcb_bin,
            }
            for key, name in TRIGGER_COLUMNS.items():
                record["object_" + name] = trigger_values[key]
            header = self.roi_readers[self.reader_index].header
            for key, name in HDR_SETTINGS.items():
                record["acq_" + name] = hdr_value(header, key)

            # Add in denormalised data for the whole sample
            for key in self.static_additions.keys():
                record[key] = self.static_additions[key]

            # Add in data from CSV tables
            for ecotaxa_column in self.column_sources.keys():
                value = None
                for column_source in self.column_sources[ecotaxa_column]:
                    candidate = True
                    if "bin_match" in column_source.keys():
                        if not ifcb_bin == column_source["bin_match"]:
                            candidate = False
                    if candidate:
                        if "roi_key_column" in column_source.keys():
                            #for row in column_source["dict"]:
                            #    if int(row[column_source["roi_key_column"]]) == roi.index:
                            #        value = row[self.match_data_keys[ecotaxa_column]]
                            try:
                                row_index = column_source["roi_key_index"][roi.index]
                                value = column_source["dict"][row_index][self.match_data_keys[ecotaxa_column]]
                            except KeyError:
                                self.job_object.error_function("KeyError on matching ROI " + str(roi.index) + " from bin \"" + self.ifcb_ids[self.reader_index] + "\" to row in CSV \"" + column_source["filename"] + "\" for column \"" + ecotaxa_column + "\"")
                        if "bin_key_column" in column_source.keys():
                            for row in column_source["dict"]:
                                if row[column_source["bin_key_column"]] == ifcb_bin:
                                    value = row[self.match_data_keys[ecotaxa_column]]
                if value == "":
                    value = None # Treat empty data cells as null
                if value is None:
                    self.job_object.error_function("Missing data for ROI " + observation_id + " for column \"" + ecotaxa_column + "\"")
                    if self.mangle_nulls:
                        if self.ecotaxa_table_header[ecotaxa_column] == "[t]":
                            record[ecotaxa_column] = "None"
                        else:
                            record[ecotaxa_column] = "-99999999"

                else:
                    record[ecotaxa_column] = value

            # Only advance indexes at the end!
            self.index += 1
            if self.index >= len(self.roi_readers[self.reader_index].rois):
                if self.reader_index < (len(self.roi_readers) - 1):
                    self.reader_index += 1
                    self.index = 0

            if self.with_images:
                record["img_file_name"] = observation_id + ".png"
                record["img_rank"] = 0
                return (record, roi.image)
            else:
                return (record, )
        raise StopIteration

class MainJob:
    def calc_progress_report(self):
        self.last_time = time.time()
        proportion = self.currently_processing/self.total_rois
        elapsed_time = self.last_time - self.first_time
        time_per_roi = elapsed_time / self.currently_processing
        remaining_rois = self.total_rois - self.currently_processing
        remaining_time = time_per_roi * remaining_rois
        self.report_progress(proportion, remaining_time)

    def __init__(self, options, progress_reporting_function = lambda prop, etr : print(str(int(prop*10000)/100) + "% done - ETR " + str(int(etr)) + "s"), log_function = lambda txt : print("[LOG] " + txt), error_function = lambda txt, err_level = None : print("[ERR] " + txt)):

        self.options = options
        self.report_progress = progress_reporting_function
        self.log_function = log_function
        self.error_function = error_function

        #print(options)

        if "table_only" in options.keys():
            self.with_images = not options["table_only"]
        else:
            self.with_images = True

        input_files_list = []
        for input_file_path in options["input_files"]:
            input_files_list.append(os.path.abspath(input_file_path))

        #print(input_files_list)

        ifcb_bins = []
        ifcb_files = []
        roi_readers = []

        intermediate_files_list = set()
        csv_files_list = set()
        for file_name in input_files_list:
            splitext = os.path.splitext(file_name)
            if (splitext[1] == ".hdr") or (splitext[1] == ".adc") or (splitext[1] == ".roi"):
                intermediate_files_list.add(splitext[0])
            elif (splitext[1] == ".csv"):
                csv_files_list.add(file_name)

        for file_name in intermediate_files_list:
            ifcb_bins.append(os.path.basename(file_name))
            ifcb_files.append(file_name)

        if len(ifcb_bins) == 0:
            raise RuntimeError("No IFCB bins supplied!")

        self.log_function("Creating ROIReaders")

        for i in range(len(ifcb_files)):
            self.log_function("Loading \"" + ifcb_files[i] + ".hdr\"")
            roi_readers.append(libifcb.ROIReader(ifcb_files[i] + ".hdr", ifcb_files[i] + ".adc", ifcb_files[i] + ".roi"))

        self.log_function("Initialising entry provider")
        self.entry_provider = IFCBEntryProvider(roi_readers, ifcb_bins, self, self.with_images, options)

        for csv_file in csv_files_list:
            self.entry_provider.add_csv_file(open(csv_file, "r"), csv_file)

        self.total_rois = self.entry_provider.total_rois

    def execute(self):
        self.first_time = time.time()
        self.currently_processing = 0
        self.transferred_rois = 0
        self.last_time = time.time()

        output_dir = os.path.dirname(self.options["output_file"])
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        if self.with_images:
            zip_files = 1
            out_zip = None
            max_size = None
            out_file = self.options["output_file"]
            out_file_se = os.path.splitext(out_file)
            if max_size is not None:
                out_zip = zipfile.ZipFile(out_file_se[0] + "_part" + str(zip_files) + out_file_se[1], 'w')
            else:
                out_zip = zipfile.ZipFile(out_file, 'w')

            container = os.path.basename(out_file_se[0]) + "_part" + str(zip_files)

            ecotaxa_md = io.StringIO()
            ecotaxa_md_writer = csv.DictWriter(ecotaxa_md, fieldnames=self.entry_provider.ecotaxa_table_header.keys(), quoting=csv.QUOTE_NONNUMERIC, delimiter='\t', lineterminator='\n')
            ecotaxa_md_writer.writeheader()
            ecotaxa_md_writer.writerow(self.entry_provider.ecotaxa_table_header)
            running_compressed_size = 0
            tsv_name_suffix = ""

            try:
                while True:
                    entry = next(self.entry_provider)
                    self.currently_processing += 1
                    tsv_name_suffix = entry[0]["sample_id"] # So every TSV is likely to have a different, but predictable name
                    ecotaxa_md_writer.writerow(entry[0])

                    imbuffer = io.BytesIO()
                    entry[1].save(imbuffer, "png")
                    imbytes = imbuffer.getvalue()
                    running_compressed_size += len(imbytes)
                    out_zip.writestr(container + "/" + entry[0]["img_file_name"], imbytes)
                    self.transferred_rois += 1

                    if (self.currently_processing % 512) == 0:
                        self.calc_progress_report()

                    if max_size is not None:
                        if running_compressed_size > max_size:
                            zip_files += 1
                            out_zip.writestr(container + "/ecotaxa_" + tsv_name_suffix + ".tsv", ecotaxa_md.getvalue())
                            out_zip.close()
                            out_zip = zipfile.ZipFile(out_file_se[0] + "_part" + str(zip_files) + out_file_se[1], 'w')
                            container = os.path.basename(out_file_se[0]) + "_part" + str(zip_files)
                            ecotaxa_md = io.StringIO()
                            ecotaxa_md_writer = csv.DictWriter(ecotaxa_md, fieldnames=self.entry_provider.ecotaxa_table_header.keys(), quoting=csv.QUOTE_NONNUMERIC, delimiter='\t', lineterminator='\n')
                            ecotaxa_md_writer.writeheader()
                            ecotaxa_md_writer.writerow(self.entry_provider.ecotaxa_table_header)
                            running_compressed_size = 0
            except StopIteration:
                pass

            out_zip.writestr(container + "/ecotaxa_" + tsv_name_suffix + ".tsv", ecotaxa_md.getvalue())
            out_zip.close()

            self.log_function("Saved " + str(self.transferred_rois) + " ROIs to EcoTaxa table")
        else:
            with open(self.options["output_file"], "w", encoding="utf-8", newline="") as ecotaxa_md: # As in the zips: UTF-8, same line ends on every system
                ecotaxa_md_writer = csv.DictWriter(ecotaxa_md, fieldnames=self.entry_provider.ecotaxa_table_header.keys(), quoting=csv.QUOTE_NONNUMERIC, delimiter='\t', lineterminator='\n')
                ecotaxa_md_writer.writeheader()
                ecotaxa_md_writer.writerow(self.entry_provider.ecotaxa_table_header)

                try:
                    while True:
                        entry = next(self.entry_provider)
                        self.currently_processing += 1
                        ecotaxa_md_writer.writerow(entry[0])
                        self.transferred_rois += 1
                        if (self.currently_processing % 512) == 0:
                            self.calc_progress_report()
                except StopIteration:
                    pass

            self.log_function("Saved " + str(self.transferred_rois) + " ROIs to EcoTaxa table")


