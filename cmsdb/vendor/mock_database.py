import os
import sys
import random
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    DateTime,
    Boolean,
    Table,
    Float,
)
from sqlalchemy.orm import relationship, sessionmaker, backref, declarative_base
from sqlalchemy import create_engine
from sqlalchemy.sql import func
import string

Base = declarative_base()


class Part(Base):
    __tablename__ = "parts"
    # general parts columns
    ID = Column(Integer, primary_key=True)
    KIND_OF_PART_ID = Column(Integer)
    KIND_OF_PART = Column(String(250))
    MANUFACTURER = Column(String(250), default="")
    BARCODE = Column(String(250), default="")
    SERIAL_NUMBER = Column(String(250))
    VERSION = Column(String(250), default="")
    NAME_LABEL = Column(String(250), default="")
    PRODUCTION_DATE = Column(String(250), default="")
    BATCH_NUMBER = Column(String(250), default="")
    DESCRIPTION = Column(String(250), default="")
    LOCATION = Column(String(250), default="")
    STATUS = Column(String(250), default="")
    # parent information
    PART_PARENT_BARCODE = Column(String(250), default="")
    PART_PARENT_SERIAL = Column(String(250), default="")
    PART_PARENT_KOP = Column(String(250), default="")
    SENSOR_SPACING = Column(String(250))
    # position of module on parent (built from two columns in construction DB)
    POSITION = Column(String(250))
    # DEE specific attributes
    INTEGRATION_STATUS = Column(String(250), default="")
    GRADE = Column(String(250), default="")
    DEE_TYPE = Column(String(250), default="")
    DEE_INTEGRATION_TYPE = Column(String(250), default="")
    # Module specific attributes
    MODULE_DAMAGE_DESCRIPTION = Column(String(250), default="")
    MODULE_INTEGRATION_STATUS = Column(String(250))
    PIGTAIL_LENGTH_CM = Column(String(250), default="")
    LPGBT_BANDWIDTH = Column(String(250), default="")
    CONTACT_POINTS = Column(String(250), default="")
    # naked fanout extended table columns
    FANOUT_TYPE = Column(String(250), default="")
    CON_LIST = Column(String(250), default="")
    MFB_ID = Column(Integer)
    SLOT_ID = Column(Integer)

    # self_reference tables: https://docs.sqlalchemy.org/en/13/orm/self_referential.html
    PART_PARENT_ID = Column(Integer, ForeignKey("parts.ID"))
    CHILDREN = relationship("Part", backref=backref("PARENT", remote_side=[ID]))


class Elog(Base):
    __tablename__ = "elog"
    ID = Column(Integer, primary_key=True)
    LOG_MESSAGE = Column(Text, default="")
    LOG_TYPE = Column(String(250), default="")
    LOG_SUBJECT = Column(String(250), default="")
    KIND_OF_PART = Column(String(250), default="")
    SERIAL_NUMBER = Column(String(250), default="")
    TIME = Column(String(250), default="")
    OPERATOR = Column(String(250), default="")
    TIME = Column(String(250), default="")
    HASH = Column(String(250), default="")
    PART_ID = Column(Integer, default=0)


class TestResult(Base):
    __tablename__ = "test_results"
    ID = Column(Integer, primary_key=True)
    HASH = Column(String(250), default="")
    KIND_OF_PART = Column(String(250), default="")
    SERIAL_NUMBER = Column(String(250), default="")
    OPTIC_TXM_T = Column(String(250), default="")
    OPTIC_TXM_V = Column(String(250), default="")
    OPTIC_TXM_X = Column(String(250), default="")
    OPTIC_TXM_TX = Column(String(250), default="")
    OPTIC_TXM_RX = Column(String(250), default="")
    OPTIC_TXM_TEST = Column(String(250), default="")
    SENSOR_TEMP_DEGC = Column(String(250), default="")
    SENSOR_TEMP_TEST = Column(String(250), default="")
    CH_DEAD = Column(String(250), default="")
    CH_DEAD_TEST = Column(String(250), default="")


def rstring(options, length=8):
    return "".join(random.choices(options, k=length))


engine = create_engine("sqlite:///mock.db")
DBSession = sessionmaker(bind=engine)

if __name__ == "__main__":

    # sql init
    Base.metadata.create_all(engine)
    session = DBSession()

    existing_parts = session.query(Part).all()
    if len(existing_parts):
        answer = input(
            "The mock DB is already seeded, do you want to reset it (y/N) ?"
        ).lower()
        if answer == "y":
            print("Cleaning up existing entries")
            session.query(Part).delete()
            session.query(Elog).delete()
            session.query(TestResult).delete()
            session.commit()
            print("Seeding new objects")
        else:
            print("Not doing anything")
            sys.exit(0)

    # add a few dee supports
    # dee types : tedd[1,2]_dd[12,34,5]_[odd,even]
    dee_id = 0
    dees = []
    chars = string.ascii_lowercase
    base_types = ["tedd1_dd12", "tedd1_dd12", "tedd2_dd34", "tedd2_dd34", "tedd2_dd5"]
    for base_type in base_types:
        for oddity in "odd", "even":
            for index in range(4):
                dee_id += 1
                barcode = f"BARCODE{dee_id:05}"
                serial = f"SERIAL{dee_id:05}"
                dees.append(
                    {
                        "BARCODE": barcode,
                        "SERIAL_NUMBER": serial,
                        "LOCATION": "Louvain",
                        "KIND_OF_PART": "TEDD DEE",
                        "DEE_TYPE": f"{base_type}_{oddity}",
                        "INTEGRATION_STATUS": "Stored",
                    }
                )
    session.add_all([Part(**dee) for dee in dees])

    # add some modules
    module_list = [
        {
            "number": 2792,
            "data": {
                "KIND_OF_PART": "2S Module",
                "SENSOR_SPACING": "1.8",
                "CONTACT_POINTS": "5",
                "PIGTAIL_LENGTH_CM": "12",
            },
        },
        {
            "number": 2768,
            "data": {
                "KIND_OF_PART": "2S Module",
                "SENSOR_SPACING": "1.8",
                "CONTACT_POINTS": "6",
                "PIGTAIL_LENGTH_CM": "12",
            },
        },
        {
            "number": 424,
            "data": {
                "KIND_OF_PART": "2S Module",
                "SENSOR_SPACING": "4.0",
                "CONTACT_POINTS": "6",
                "PIGTAIL_LENGTH_CM": "12",
            },
        },
        {
            "number": 2792,
            "data": {
                "KIND_OF_PART": "PS Module",
                "SENSOR_SPACING": "4.0",
                "LPGBT_BANDWIDTH": "10Gbps",
                "PIGTAIL_LENGTH_CM": "15",
            },
        },
        {
            "number": 2792,
            "data": {
                "KIND_OF_PART": "PS Module",
                "SENSOR_SPACING": "4.0",
                "LPGBT_BANDWIDTH": "5Gbps",
                "PIGTAIL_LENGTH_CM": "15",
            },
        },
    ]
    locations = ["CERN", "Louvain"]

    modules = []
    for index, ml in enumerate(module_list):
        for ii in range(ml["number"]):
            i = index * 10000 + ii
            common_dict = {
                "BARCODE": "{}{}".format(i, "BARCODE"),
                "SERIAL_NUMBER": "{}_{}".format(i, "serial"),
                "STATUS": "Good",
                "MODULE_INTEGRATION_STATUS": "Stored",
                "LOCATION": random.choice(locations),
                "GRADE": random.choice("ABF")
            }
            modules.append({**common_dict, **ml["data"]})

    module_objects = [Part(**module) for module in modules]
    session.add_all(module_objects)
    session.commit()

    # attach carrier plates to modules
    carriers = []
    for module in module_objects:
        cid = f"CARRIER_FOR_{module.ID}"
        carrier = {
            "KIND_OF_PART": (
                "PS Carrier" if module.KIND_OF_PART == "PS Module" else "2S Carrier"
            ),
            "PART_PARENT_ID": module.ID,
            "PART_PARENT_SERIAL": module.SERIAL_NUMBER,
            "PART_PARENT_KOP": module.KIND_OF_PART,
            "LOCATION": module.LOCATION,
            "BARCODE": cid,
            "SERIAL_NUMBER": cid,
            "NAME_LABEL": cid,
        }
        carriers.append(carrier)
    session.add_all([Part(**carrier) for carrier in carriers])

    # add optical fanouts
    fanouts = []
    fanout_translation = {
        "2": {
            "cms_code": "2",
            "lengths": [220],
            "prod_code": "XPMR157",
            "xpmr_code": "XPMR157",
        },
        "3": {
            "cms_code": "3",
            "lengths": [190],
            "prod_code": "XPMR158",
            "xpmr_code": "XPMR158",
        },
        "4": {
            "cms_code": "4",
            "lengths": [160],
            "prod_code": "XPMR159",
            "xpmr_code": "XPMR159",
        },
        "5": {
            "cms_code": "5",
            "lengths": [130],
            "prod_code": "XPMR160",
            "xpmr_code": "XPMR160",
        },
        "6": {
            "cms_code": "6",
            "lengths": [100],
            "prod_code": "XPMR161",
            "xpmr_code": "XPMR161",
        },
        "1.2": {
            "cms_code": "1.2",
            "lengths": [220, 250],
            "prod_code": "XPMR162",
            "xpmr_code": "XPMR162",
        },
        "2.1": {
            "cms_code": "2.1",
            "lengths": [220, 220],
            "prod_code": "XPMR163",
            "xpmr_code": "XPMR163",
        },
        "2.2": {
            "cms_code": "2.2",
            "lengths": [190, 220],
            "prod_code": "XPMR164",
            "xpmr_code": "XPMR164",
        },
        "3.1": {
            "cms_code": "3.1",
            "lengths": [190, 190],
            "prod_code": "XPRM121",
            "xpmr_code": "XPRM121",
        },
        "3.2": {
            "cms_code": "3.2",
            "lengths": [160, 190],
            "prod_code": "XPMR122",
            "xpmr_code": "XPMR122",
        },
        "4.1": {
            "cms_code": "4.1",
            "lengths": [160, 160],
            "prod_code": "XPMR128",
            "xpmr_code": "XPMR128",
        },
        "4.2": {
            "cms_code": "4.2",
            "lengths": [130, 160],
            "prod_code": "XPMR129",
            "xpmr_code": "XPMR129",
        },
        "5.1": {
            "cms_code": "5.1",
            "lengths": [130, 130],
            "prod_code": "XPMR131",
            "xpmr_code": "XPMR131",
        },
        "5.2": {
            "cms_code": "5.2",
            "lengths": [100, 130],
            "prod_code": "XPMR132",
            "xpmr_code": "XPMR132",
        },
        "6.1": {
            "cms_code": "6.1",
            "lengths": [100, 100],
            "prod_code": "XPMR165",
            "xpmr_code": "XPMR165",
        },
        "6.2": {
            "cms_code": "6.2",
            "lengths": [70, 100],
            "prod_code": "XPMR134",
            "xpmr_code": "XPMR134",
        },
        "2.1.2": {
            "cms_code": "2.1.2",
            "lengths": [190, 220, 220],
            "prod_code": "XPMR166",
            "xpmr_code": "XPMR166",
        },
        "2.2.2": {
            "cms_code": "2.2.2",
            "lengths": [190, 190, 220],
            "prod_code": "XPMR167",
            "xpmr_code": "XPMR167",
        },
        "2.2.3": {
            "cms_code": "2.2.3",
            "lengths": [160, 190, 220],
            "prod_code": "XPMR168",
            "xpmr_code": "XPMR168",
        },
        "3.1.1": {
            "cms_code": "3.1.1",
            "lengths": [190, 190, 190],
            "prod_code": "XPMR169",
            "xpmr_code": "XPMR169",
        },
        "3.1.2": {
            "cms_code": "3.1.2",
            "lengths": [160, 190, 190],
            "prod_code": "XPMR135",
            "xpmr_code": "XPMR135",
        },
        "3.2.2": {
            "cms_code": "3.2.2",
            "lengths": [160, 160, 190],
            "prod_code": "XPMR170",
            "xpmr_code": "XPMR170",
        },
        "3.2.3": {
            "cms_code": "3.2.3",
            "lengths": [130, 160, 190],
            "prod_code": "XPMR171",
            "xpmr_code": "XPMR171",
        },
        "4.1.1": {
            "cms_code": "4.1.1",
            "lengths": [160, 160, 160],
            "prod_code": "XPMR172",
            "xpmr_code": "XPMR172",
        },
        "4.1.2": {
            "cms_code": "4.1.2",
            "lengths": [130, 160, 160],
            "prod_code": "XPMR136",
            "xpmr_code": "XPMR136",
        },
        "4.2.2": {
            "cms_code": "4.2.2",
            "lengths": [130, 130, 160],
            "prod_code": "XPMR137",
            "xpmr_code": "XPMR137",
        },
        "4.2.3": {
            "cms_code": "4.2.3",
            "lengths": [100, 130, 160],
            "prod_code": "XPMR173",
            "xpmr_code": "XPMR173",
        },
        "5.1.1": {
            "cms_code": "5.1.1",
            "lengths": [130, 130, 130],
            "prod_code": "XPMR138",
            "xpmr_code": "XPMR138",
        },
        "5.1.2": {
            "cms_code": "5.1.2",
            "lengths": [100, 130, 130],
            "prod_code": "XPMR139",
            "xpmr_code": "XPMR139",
        },
        "5.2.2": {
            "cms_code": "5.2.2",
            "lengths": [100, 100, 130],
            "prod_code": "XPMR174",
            "xpmr_code": "XPMR174",
        },
        "5.2.3": {
            "cms_code": "5.2.3",
            "lengths": [70, 100, 130],
            "prod_code": "XPMR140",
            "xpmr_code": "XPMR140",
        },
        "5.3.3": {
            "cms_code": "5.3.3",
            "lengths": [70, 70, 130],
            "prod_code": "XPMR175",
            "xpmr_code": "XPMR175",
        },
        "6.1.1": {
            "cms_code": "6.1.1",
            "lengths": [100, 100, 100],
            "prod_code": "XPMR141",
            "xpmr_code": "XPMR141",
        },
        "6.1.2": {
            "cms_code": "6.1.2",
            "lengths": [70, 100, 100],
            "prod_code": "XPMR142",
            "xpmr_code": "XPMR142",
        },
        "6.2.2": {
            "cms_code": "6.2.2",
            "lengths": [70, 70, 100],
            "prod_code": "XPMR176",
            "xpmr_code": "XPMR176",
        },
        "1.1.1.2": {
            "cms_code": "1.1.1.2",
            "lengths": [220, 250, 250, 250],
            "prod_code": "XPMR143",
            "xpmr_code": "XPMR143",
        },
        "2.1.1.1": {
            "cms_code": "2.1.1.1",
            "lengths": [220, 220, 220, 220],
            "prod_code": "XPMR177",
            "xpmr_code": "XPMR177",
        },
        "2.1.2.2": {
            "cms_code": "2.1.2.2",
            "lengths": [190, 190, 220, 220],
            "prod_code": "XPMR144",
            "xpmr_code": "XPMR144",
        },
        "2.2.2.3": {
            "cms_code": "2.2.2.3",
            "lengths": [160, 190, 190, 220],
            "prod_code": "XPMR178",
            "xpmr_code": "XPMR178",
        },
        "3.1.1.1": {
            "cms_code": "3.1.1.1",
            "lengths": [190, 190, 190, 190],
            "prod_code": "XPMR145",
            "xpmr_code": "XPMR145",
        },
        "3.1.2.2": {
            "cms_code": "3.1.2.2",
            "lengths": [160, 160, 190, 190],
            "prod_code": "XPMR179",
            "xpmr_code": "XPMR179",
        },
        "3.2.2.2": {
            "cms_code": "3.2.2.2",
            "lengths": [160, 160, 160, 190],
            "prod_code": "XPMR180",
            "xpmr_code": "XPMR180",
        },
        "4.1.1.1": {
            "cms_code": "4.1.1.1",
            "lengths": [160, 160, 160, 160],
            "prod_code": "XPMR181",
            "xpmr_code": "XPMR181",
        },
        "4.1.1.2": {
            "cms_code": "4.1.1.2",
            "lengths": [130, 160, 160, 160],
            "prod_code": "XPMR182",
            "xpmr_code": "XPMR182",
        },
        "4.1.2.2": {
            "cms_code": "4.1.2.2",
            "lengths": [130, 130, 160, 160],
            "prod_code": "XPMR146",
            "xpmr_code": "XPMR146",
        },
        "4.1.2.3": {
            "cms_code": "4.1.2.3",
            "lengths": [100, 130, 160, 160],
            "prod_code": "XPMR183",
            "xpmr_code": "XPMR183",
        },
        "4.2.2.2": {
            "cms_code": "4.2.2.2",
            "lengths": [130, 130, 130, 160],
            "prod_code": "XPMR197",
            "xpmr_code": "XPMR197",
        },
        "4.2.2.3": {
            "cms_code": "4.2.2.3",
            "lengths": [100, 130, 130, 160],
            "prod_code": "XPMR184",
            "xpmr_code": "XPMR184",
        },
        "4.2.3.3": {
            "cms_code": "4.2.3.3",
            "lengths": [100, 100, 130, 160],
            "prod_code": "XPMR185",
            "xpmr_code": "XPMR185",
        },
        "5.1.1.1": {
            "cms_code": "5.1.1.1",
            "lengths": [130, 130, 130, 130],
            "prod_code": "XPMR186",
            "xpmr_code": "XPMR186",
        },
        "5.1.1.2": {
            "cms_code": "5.1.1.2",
            "lengths": [100, 130, 130, 130],
            "prod_code": "XPMR187",
            "xpmr_code": "XPMR187",
        },
        "5.1.2.2": {
            "cms_code": "5.1.2.2",
            "lengths": [100, 100, 130, 130],
            "prod_code": "XPMR188",
            "xpmr_code": "XPMR188",
        },
        "5.1.2.3": {
            "cms_code": "5.1.2.3",
            "lengths": [70, 100, 130, 130],
            "prod_code": "XPMR189",
            "xpmr_code": "XPMR189",
        },
        "5.2.2.2": {
            "cms_code": "5.2.2.2",
            "lengths": [100, 100, 100, 130],
            "prod_code": "XPMR198",
            "xpmr_code": "XPMR198",
        },
        "5.2.2.3": {
            "cms_code": "5.2.2.3",
            "lengths": [70, 100, 100, 130],
            "prod_code": "XPMR190",
            "xpmr_code": "XPMR190",
        },
        "5.2.3.3": {
            "cms_code": "5.2.3.3",
            "lengths": [70, 70, 100, 130],
            "prod_code": "XPMR191",
            "xpmr_code": "XPMR191",
        },
        "6.1.1.2": {
            "cms_code": "6.1.1.2",
            "lengths": [70, 100, 100, 100],
            "prod_code": "XPMR192",
            "xpmr_code": "XPMR192",
        },
        "6.1.2.2": {
            "cms_code": "6.1.2.2",
            "lengths": [70, 70, 100, 100],
            "prod_code": "XPMR193",
            "xpmr_code": "XPMR193",
        },
        "4.1.2.2.3": {
            "cms_code": "4.1.2.2.3",
            "lengths": [100, 130, 130, 160, 160],
            "prod_code": "XPMR194",
            "xpmr_code": "XPMR194",
        },
        "5.2.2.3.3": {
            "cms_code": "5.2.2.3.3",
            "lengths": [70, 70, 100, 100, 130],
            "prod_code": "XPMR195",
            "xpmr_code": "XPMR195",
        },
        "6.1.1.1.2": {
            "cms_code": "6.1.1.1.2",
            "lengths": [70, 100, 100, 100, 100],
            "prod_code": "XPMR196",
            "xpmr_code": "XPMR196",
        },
    }

    fanout_types = {
        "5.1": 504,
        "5.2.2": 438,
        "5.2": 412,
        "5.1.2": 318,
        "5.2.2.3": 296,
        "6.1": 256,
        "4.2": 228,
        "6.1.2": 228,
        "4.1": 220,
        "5.1.1": 174,
        "4.2.2": 168,
        "5.2.3": 162,
        "5.1.2.2": 144,
        "3.2": 120,
        "4.1.2": 120,
        "3.1.2.2": 112,
        "5": 112,
        "3.1": 104,
        "4.1.2.2": 104,
        "3.2.2": 102,
        "4.1.1.1": 96,
        "4.1.1.2": 80,
        "4.2.2.3": 80,
        "4.1.1": 78,
        "3.1.2": 72,
        "5.2.3.3": 72,
        "4.2.2.2": 64,
        "4": 60,
        "4.2.3": 54,
        "6.2": 52,
        "5.2.2.3.3": 50,
        "2.2": 48,
        "3.2.2.2": 48,
        "6.1.1": 48,
        "5.2.2.2": 48,
        "6.1.1.2": 48,
        "3.1.1.1": 40,
        "5.1.1.2": 40,
        "4.2.3.3": 40,
        "2.1.2": 36,
        "3.2.3": 30,
        "2.2.3": 30,
        "5.3.3": 30,
        "4.1.2.2.3": 30,
        "2.2.2": 24,
        "6.2.2": 24,
        "2.1.2.2": 24,
        "1.1.1.2": 24,
        "2.2.2.3": 24,
        "2.1.1.1": 24,
        "6.1.2.2": 24,
        "5.1.2.3": 24,
        "6": 20,
        "6.1.1.1.2": 20,
        "3": 18,
        "5.1.1.1": 16,
        "4.1.2.3": 16,
        "3.1.1": 12,
        "2.1": 8,
        "1.2": 8,
        "2": 6,
    }
    base_data = {
        "KIND_OF_PART": "Naked Fanout",
        "INTEGRATION_STATUS": "Stored",
        "LOCATION": "Louvain",
    }
    uid = 0
    for ftype, number in fanout_types.items():
        fanout_type = fanout_translation.get(ftype, {}).get("xpmr_code", None)
        for fid in range(number):
            uid += 1
            code = f"P{uid:07d}"
            fanouts.append(
                {
                    **base_data,
                    "SERIAL_NUMBER": code,
                    "BARCODE": code,
                    "NAME_LABEL": code,
                    "FANOUT_TYPE": fanout_type,
                }
            )
    session.add_all([Part(**fanout) for fanout in fanouts])

    # add some octopi (since the local database is not used in mock mode)
    octopi = [
        {
            "BARCODE": rstring(chars).upper(),
            "SERIAL_NUMBER": f"SERIAL_{i}",
            "KIND_OF_PART": "octopus",
            "STATUS": "Stored",
            "LOCATION": "Louvain",
        }
        for i in range(100)
    ]
    session.add_all([Part(**octopus) for octopus in octopi])

    session.commit()
