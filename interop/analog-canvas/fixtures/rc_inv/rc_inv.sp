* PlainAnalog public zero-NDA RNL 0.4 round-trip fixture: CMOS inverter with RC load
.model nch nmos level=1
.model pch pmos level=1
M1 out in 0 0 nch w=2u l=0.5u
M2 out in vdd vdd pch w=4u l=0.5u
R1 out flt 10k
C1 flt 0 200f
Vdd vdd 0 1.8
Vin in 0 0.9
* @RNL(type="header") { @USE-PACKAGE(name="rnl-std-all", version="0.4"); @VERSION("0.4")}
* @RNL {
*   # @SELECT-INSTANCE(name="M*", recursive=true) => @SET-SYMBOL $NMOS;
*   # @SELECT-INSTANCE(type="pmos", recursive=true) => @SET-SYMBOL $PMOS;
*   &vdd @ADD-TO $SUPPLY_NET_SET;
*   #M1 @PLACE(0, -4); #M2 @PLACE(0, 4);
*   #R1 @PLACE(10, 0) => @ORIENT("R90"); #C1 @PLACE(18, -4);
*   #Vdd @PLACE(-14, 4); #Vin @PLACE(-14, -4);
*   &out @WIRE {#M2:1 #M1:1};
*   &out @WIRE {#M1:1 #R1:1};
*   &flt @WIRE {#R1:2 #C1:1};
*   &in @WIRE {#M1:2 #M2:2};
*   &in @WIRE {#Vin:1 #M1:2};
*   %g1 = $GROUND @ATTACH #M1:3::net => @PLACE(0, -9); #M1:3::net @WIRE {#M1:3 %g1:p};
*   %gc = $GROUND @ATTACH #C1:2::net => @PLACE(18, -9); #C1:2::net @WIRE {#C1:2 %gc:p};
*   %gv = $GROUND @ATTACH #Vdd:2::net => @PLACE(-14, -1); #Vdd:2::net @WIRE {#Vdd:2 %gv:p};
*   %gi = $GROUND @ATTACH #Vin:2::net => @PLACE(-14, -9); #Vin:2::net @WIRE {#Vin:2 %gi:p};
*   %s2 = $SUPPLY @ATTACH #M2:3::net => @PLACE(0, 9); #M2:3::net @WIRE {#M2:3 %s2:p};
*   %sv = $SUPPLY @ATTACH #Vdd:1::net => @PLACE(-14, 9); #Vdd:1::net @WIRE {#Vdd:1 %sv:p}
* }
.end
