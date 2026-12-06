package qa.horizon.jei.mixin;

import io.netty.channel.ChannelHandlerContext;
import net.minecraft.network.Connection;
import net.minecraft.network.PacketSendListener;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.common.ClientboundCustomPayloadPacket;
import net.minecraft.network.protocol.common.ServerboundCustomPayloadPacket;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import qa.horizon.jei.JeiProbe;

@Mixin(Connection.class)
abstract class TransferMixin {
    @Inject(method = "send(Lnet/minecraft/network/protocol/Packet;Lnet/minecraft/network/PacketSendListener;Z)V",
        at = @At("HEAD"), remap = false)
    private void send(Packet<?> packet, PacketSendListener callback, boolean flush, CallbackInfo ci) {
        if (packet instanceof ServerboundCustomPayloadPacket custom) {
            JeiProbe.transferPacket(custom.payload(), true);
        }
    }

    @Inject(method = "channelRead0(Lio/netty/channel/ChannelHandlerContext;Lnet/minecraft/network/protocol/Packet;)V",
        at = @At("HEAD"), remap = false)
    private void receive(ChannelHandlerContext ctx, Packet<?> packet, CallbackInfo ci) {
        if (packet instanceof ClientboundCustomPayloadPacket custom) {
            JeiProbe.transferPacket(custom.payload(), false);
        }
    }
}
